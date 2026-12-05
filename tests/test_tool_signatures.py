"""Every tool's advertised arguments match what its function accepts, and
set_wallpaper works when the model calls it (a dry system stands in for
Windows: the real wallpaper is never changed)."""

from helpers import FILES_DIR, TEMP_DIR, check, finish  # must be the first import

import inspect
import types as pytypes

import assistant.core as core_module

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402
from assistant.computer import DrySystem  # noqa: E402
from assistant.toolkit import Param, Tool  # noqa: E402

j = app_module.core


def target(function):
    """The function that really runs: wrappers that only pass **kwargs on
    (like explained() for the computer tools) are looked through."""
    params = inspect.signature(function).parameters.values()
    if all(p.kind == p.VAR_KEYWORD for p in params):
        inner = [c.cell_contents for c in (function.__closure__ or ()) if callable(c.cell_contents)]
        if len(inner) == 1:
            return target(inner[0])
    return function


def contract_problems(tool):
    """What's wrong between the tool's declared params and its function."""
    signature = inspect.signature(target(tool.function))
    takes_any = any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values())
    accepted = {name for name, p in signature.parameters.items()
                if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    required = {name for name, p in signature.parameters.items()
                if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY) and p.default is p.empty}
    problems = []
    if not takes_any:
        problems += [f"declares '{name}' but the function doesn't take it" for name in set(tool.params) - accepted]
    problems += [f"the function needs '{name}' but it isn't declared" for name in required - set(tool.params)]
    problems += [f"'{name}' is optional for the model but the function requires it"
                 for name in required & set(tool.params) if not tool.params[name].required]
    return problems


# --- the checker itself catches a mismatch like the old set_wallpaper one
broken = Tool(name="broken", description="x", function=lambda name: name, risk="read",
              params={"file": Param("string", "x")})
check("the check finds a declared argument the function doesn't take",
      any("declares 'file'" in p for p in contract_problems(broken)))
check("and a required argument that isn't declared",
      any("needs 'name'" in p for p in contract_problems(broken)))
wrapped = Tool(name="wrapped", description="x", risk="read", params={"file": Param("string", "x")},
               function=(lambda f: (lambda **kwargs: f(**kwargs)))(lambda name: name))
check("it looks through **kwargs wrappers", any("declares 'file'" in p for p in contract_problems(wrapped)))

# --- every registered tool
tools = j.registry.all()
check("all tools are registered", len(tools) >= 24)
for tool in tools:
    problems = contract_problems(tool)
    check(f"{tool.name}: arguments match its function" + (f" ({'; '.join(problems)})" if problems else ""),
          not problems)

# --- set_wallpaper through the real tool-calling path
wallpaper_tool = j.registry.get("set_wallpaper")
check("set_wallpaper asks for the file name as 'name'", set(wallpaper_tool.params) == {"name"})
check("it still runs without approval (control risk, as before)",
      wallpaper_tool.risk == "control" and not wallpaper_tool.needs_approval)

original = TEMP_DIR / "current-wallpaper.jpg"
original.write_bytes(b"the user's wallpaper")
dry = DrySystem()
dry.wallpaper = str(original)
j.computer.system = dry
downloads = FILES_DIR / "downloads"
downloads.mkdir(parents=True, exist_ok=True)
photo = downloads / "pixabay-photo-7-lake.jpg"
photo.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 60)


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args):
    return pytypes.SimpleNamespace(function_calls=[pytypes.SimpleNamespace(name=name, args=args)], text=None)


rounds, sent = [], []


def fake_stream(model, contents, config):
    sent.append(list(contents))
    for chunk in rounds.pop(0):
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", ""


def ask(arguments):
    sent.clear()
    rounds[:] = [[call("set_wallpaper", arguments)], [text("Done, Chief.")]]
    events = list(j.respond_stream("Set the lake photo as my wallpaper."))
    action = [e["action"] for e in events if e["type"] == "action"][0]
    response = sent[-1][-1].parts[0].function_response.response["result"]
    return events[-1], action, response


done, action, response = ask({"name": "downloads/pixabay-photo-7-lake.jpg"})
check("the model's call sets the wallpaper",
      dry.calls[-1] == ("wallpaper", str(photo.resolve())) and dry.wallpaper == str(photo.resolve()))
check("the action is logged as completed", action["status"] == "completed"
      and action["summary"] == "Set downloads/pixabay-photo-7-lake.jpg as your wallpaper")
check("the model gets the result", response.get("wallpaper") == "pixabay-photo-7-lake.jpg")
check("and the reply goes through", done["reply"] == "Done, Chief." and not done["is_status"])

calls_before = len(dry.calls)
done, action, response = ask({"name": "pixabay-photo-7-lake.jpg"})
check("the plain file name works too", action["status"] == "completed" and len(dry.calls) > calls_before)

calls_before = len(dry.calls)
done, action, response = ask({"file": "downloads/pixabay-photo-7-lake.jpg"})
check("the old argument name is refused before anything runs",
      action["status"] == "invalid" and "Unknown argument" in response["error"] and len(dry.calls) == calls_before)

done, action, response = ask({"name": "downloads/missing.jpg"})
check("a missing photo is explained to the model, not a crash",
      action["status"] == "failed" and "no downloaded photo" in response["error"] and len(dry.calls) == calls_before)

done, action, response = ask({"name": "../current-wallpaper.jpg"})
check("files outside downloads are still refused",
      action["status"] == "failed" and len(dry.calls) == calls_before)

finish()
