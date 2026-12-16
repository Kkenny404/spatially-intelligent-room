"""
agent.py — the planner: Claude turns a natural-language request into Room Spec ops.

Terminal side only (imports anthropic; never imported by spatial/ or by UE). The key is read from
ANTHROPIC_API_KEY and is never written to a file or a log.

One "stage" is: a brief + targets -> a plan dict {"ops": [...], "notes": "..."} -> apply_plan ->
validators. If the plan is rejected, the errors go back to the model, up to MAX_PLAN_ATTEMPTS times.
API failures are retried API_TRIES times with growing waits; each retry is counted in the log.

The planner is injected (anything with .complete(system, messages)), so the whole loop can be tested
offline with a fake planner — see tests/test_agent.py.
"""
import json
import os
import time

import anthropic

from spatial import ops, registry, schema, validators, walk

MODEL = "claude-opus-5-5"
EFFORT = "high"
MAX_TOKENS = 16000
API_TRIES = 3
BACKOFF = (2, 8, 30)            # seconds between API retries
MAX_PLAN_ATTEMPTS = 5
MAX_FEEDBACK_ERRORS = 12        # errors sent back to the model per rejected plan (one example per rule)


class PlanFailed(Exception):
    """No plan was accepted. Carries every attempt, so the run log is still complete."""

    def __init__(self, message, attempts):
        Exception.__init__(self, message)
        self.attempts = attempts


# ---------------------------------------------------------------- prompt

def _param_table():
    """Per type: the params the type reads (defaults shown) and the style slots the schema accepts."""
    lines = []
    for name, t in registry.TYPES.items():
        params = json.dumps(t.params) if t.params else "{}"
        line = "- %s: params defaults %s; style slots: %s" % (
            name, params, ", ".join(sorted(t.style)) or "-")
        if name == "item":
            line += "; params.shape is one of cube / cylinder / sphere / cone"
        lines.append(line)
    return "\n".join(lines)


def system_prompt():
    return """You are the planner of a spatial room agent. You edit a Room Spec (JSON) by returning
structured ops. The scene in Unreal is generated from the spec; the spec is the only source of truth.

Coordinates: centimetres. x = depth into the room from the front wall (x = 0 is the wall with the
door; the doorway spans y 30-110), y = left to right, z = height above the floor. Furniture stands on
the floor at z 0 unless it is wall mounted (then give z and keep it touching a wall). Items rest on a
spot ("on": "spot_...") or on the floor.

Every type the spec knows (this is the whole list — no other type name is accepted):
{types}

Defaults and allowed keys, per type (omit "params", "style", "size", "z" or "yaw" to keep the default):
{params}

Style: a value is either a palette material name or an [r, g, b] list in 0..1. Only the slots listed
above exist for a type — an item's colour slot is "main", not "color"; a sofa also has "accent".
Item shape: params {{"shape": "cylinder"}} etc.; anything but cube / cylinder / sphere / cone is
rejected.

Spot labels: "spot_" + <object id> + <surface name> + "_" + <letter>. A tall_shelf with id "shelf"
has boards shelf1..shelf5 and spots spot_shelf1_a .. spot_shelf5_c (3 per board, a/b/c across the
depth); a desk with id "desk" has spot_desk_1..3; a sofa spot_sofa_1..3; a coffee table
spot_coffee_1..2; a wall_shelf spot_wall_a and spot_wall_b (its surface is named by
params.spot_name, default is the object id); a side_table spot_side_table_1; a stool spot_stool_1; a
low_shelf with id "low" has spot_low1_a, spot_low2_a, spot_lowtop_a, spot_lowtop_b.
Spots exist only after the furniture that owns them is in the spec: ops are applied in order, so add
the furniture before the items that rest on it, using the id you gave it.

Ops you may return (each a JSON object in "ops", applied in order):
  {{"op": "add", "type": "sofa", "id": "sofa", "pos": [250, 45], "yaw": 0, "z": 0,
    "size": [200, 90, 85], "style": {{"main": "warm_fabric", "accent": "wool"}},
    "params": {{"seat": 45}}, "role": "...", "capabilities": [...], "on": "spot_..." (items only)}}
  {{"op": "remove", "id": "...", "items": "error" | "remove"}}
  {{"op": "move", "id": "...", "pos": [x, y], "z": ... (optional), "on": "spot_..." (items)}}
  {{"op": "rotate", "id": "...", "yaw": <absolute degrees>}}
  {{"op": "repurpose", "id": "...", "role": "...", "capabilities": [...], "add_capabilities": [...]}}

Rules the validators enforce, in this order — a plan failing one of them comes back to you:
  1. collision: two objects may not overlap in space (items touching their surface are fine).
  2. support: nothing floats. Items are exactly on an existing spot of an existing object, or at
     floor height (a rug top counts as floor). Furniture is on the floor (z 0) or wall mounted and
     touching a wall.
  3. bounds: everything inside the room, below the walls, and nothing within 40 cm in front of the
     door (x 0-40, y 30-110).
  4. walkability: the bodies you are given must be able to walk from the door to their targets.

Reuse rule: before adding a piece of furniture, existing furniture that could do the job (same type,
or its type lists the new role under "can be repurposed as") must be used instead by move / rotate /
repurpose. If you still add, either state the reason in the add op as "reason" or turn down each
candidate in "reuse_rejected": {{"<id>": "why not"}}. Do not add what you can reuse.

Return ONLY a JSON object, no text around it, no code fences:
{{"notes": "one or two sentences on what you did", "ops": [ ... ]}}""".format(
        types=registry.describe(), params=_param_table())


def user_prompt(spec, brief, targets, notes="", seed_errors=()):
    out = ["Current Room Spec:\n" + schema.dumps(spec), "", "Request: " + brief.strip()]
    if notes:
        out += ["", "Body notes for this stage: " + notes.strip()]
    out += ["", "After the plan:"]
    for t in targets:
        what = t.get("object") or t.get("spot") or t.get("surface") or t.get("at")
        verb = "climb onto" if t.get("kind") == "climb" else "reach"
        out.append(f"- {t['body']} must {verb} {what}")
    if not targets:
        out.append("- no targets for this stage")
    if seed_errors:
        out += ["", "The current spec already fails these checks (fix them with this plan):"]
        for e in seed_errors:
            out.append("- " + json.dumps({k: e[k] for k in ("rule", "body", "target", "msg") if k in e}))
    out += ["", "Return the complete plan now."]
    return "\n".join(out)


def validate_targets(spec, targets, bodies=None):
    """Walk targets through validators (staged, first failing stage only), then climb targets."""
    walk_t = [t for t in targets if t.get("kind") != "climb"]
    climb_t = [t for t in targets if t.get("kind") == "climb"]
    errs = validators.validate(spec, walk_t, bodies)
    if climb_t:
        for e in walk.check_climb(spec, climb_t, bodies):
            e["stage"] = "climb"
            errs.append(e)
    return errs


def defaults_used(plan):
    """id -> params keys the plan left out, so a stage result says what fell back to defaults."""
    out = {}
    for op in plan.get("ops", []) if isinstance(plan, dict) else []:
        if not isinstance(op, dict) or op.get("op") != "add":
            continue
        t = registry.TYPES.get(op.get("type"))
        if t is None or not t.params:
            continue
        given = op.get("params") or {}
        missing = [k for k in t.params if k not in given]
        if missing:
            out[op.get("id") or t.name] = missing
    return out


def feedback_prompt(errors):
    """One full example per rule, with the count: 19 errors that are 8 repeats teach nothing new."""
    groups, order = {}, []
    for e in errors:
        r = e.get("rule", "?")
        if r not in groups:
            groups[r] = []
            order.append(r)
        groups[r].append(e)
    shown = []
    for r in order[:MAX_FEEDBACK_ERRORS]:
        es = groups[r]
        ex = {k: es[0][k] for k in ("rule", "object", "body", "target", "op_index", "msg") if k in es[0]}
        if len(es) > 1:
            ex["count"] = len(es)
            others = []
            for e in es[1:]:
                who = e.get("object") or e.get("target") or e.get("body")
                if who and who not in others:
                    others.append(who)
            if others:
                ex["also"] = others[:8]
        shown.append(ex)
    tail = ""
    if len(order) > MAX_FEEDBACK_ERRORS:
        tail = " (%d more rule groups omitted)" % (len(order) - MAX_FEEDBACK_ERRORS)
    return ("That plan was rejected by the validators. One example per rule, with the total number "
            "of errors of that rule:\n" + json.dumps(shown, indent=1) + tail +
            "\n\nReturn the complete corrected plan (all ops, not only the fixes).")


# ---------------------------------------------------------------- plan parsing

def parse_plan(text):
    """Pull the JSON object out of a model reply. Raises ValueError if there is no usable plan."""
    s = text.strip()
    if "```" in s:
        parts = s.split("```")
        for p in parts:
            p = p.strip()
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("{"):
                s = p
                break
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("reply contains no JSON object")
    try:
        plan = json.loads(s[i:j + 1])
    except ValueError as e:
        raise ValueError(f"reply is not valid JSON: {e}")
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    if not isinstance(plan.get("ops"), list):
        raise ValueError("plan needs an 'ops' list")
    return plan


# ---------------------------------------------------------------- the API client

class Planner(object):
    """Claude via the anthropic SDK. Reads the key from ANTHROPIC_API_KEY only."""

    def __init__(self, api_key=None, model=MODEL, effort=EFFORT, tries=API_TRIES, backoff=BACKOFF,
                 sleep=time.sleep):
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise SystemExit("ANTHROPIC_API_KEY is not set.\n"
                             "  export ANTHROPIC_API_KEY='...' in this terminal, then run again.\n"
                             "(Nothing is written to disk; use --replay to run without a key.)")
        self.client = anthropic.Anthropic(api_key=key, max_retries=0)
        self.model, self.effort, self.tries, self.backoff, self.sleep = model, effort, tries, backoff, sleep

    def complete(self, system, messages):
        """One planning request with up to `tries` API retries. Returns (text, meta)."""
        retry_log = []
        for n in range(self.tries):
            try:
                with self.client.messages.stream(
                        model=self.model, max_tokens=MAX_TOKENS,
                        thinking={"type": "adaptive"},
                        output_config={"effort": self.effort},
                        system=system, messages=messages) as stream:
                    msg = stream.get_final_message()
            except anthropic.AuthenticationError:
                raise SystemExit("The API key was rejected (AuthenticationError). Check ANTHROPIC_API_KEY.")
            except anthropic.PermissionDeniedError as e:
                raise RuntimeError(f"API key lacks permission: {e}")
            except anthropic.APIConnectionError as e:
                err, status = type(e).__name__, None
            except anthropic.RateLimitError as e:
                err, status = "rate_limit", 429
            except anthropic.APIStatusError as e:
                if e.status_code < 500 and e.status_code != 429:
                    raise
                err, status = "api_error", e.status_code
            else:
                if msg.stop_reason == "refusal":
                    details = getattr(msg, "stop_details", None)
                    raise SystemExit(f"The API declined this request ({getattr(details, 'category', '?')}).")
                if msg.stop_reason == "max_tokens":
                    raise RuntimeError("The reply hit max_tokens; the plan is truncated.")
                text = "".join(b.text for b in msg.content if b.type == "text")
                meta = {"api_retries": n, "retry_log": retry_log, "model": self.model,
                        "input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}
                return text, meta
            wait = self.backoff[min(n, len(self.backoff) - 1)]
            retry_log.append({"n": n + 1, "error": err, "status": status, "wait_s": wait})
            if n < self.tries - 1:
                self.sleep(wait)
        raise RuntimeError("API failed %d times: %s" % (self.tries, retry_log))


# ---------------------------------------------------------------- the plan loop

def solve(spec, brief, targets, planner, max_attempts=MAX_PLAN_ATTEMPTS, on_plan=None,
          bodies=None, notes="", seed_errors=()):
    """Ask for a plan, apply and validate it, feed errors back. Returns the accepted result.

    on_plan(plan, n) is called the moment a plan exists, before it is applied — the caller writes it
    to disk there, so a crash later in the stage can resume from the saved plan.
    seed_errors are errors the incoming spec already has (an embodied change); they are shown to the
    model in the first request and also returned with the result.
    """
    system = system_prompt()
    messages = [{"role": "user", "content": user_prompt(spec, brief, targets, notes, seed_errors)}]
    attempts = []
    for n in range(max_attempts):
        text, meta = planner.complete(system, messages)
        rec = {"n": n + 1, "api_retries": meta.get("api_retries", 0),
               "retry_log": meta.get("retry_log", []),
               "model": meta.get("model"), "tokens": [meta.get("input_tokens"), meta.get("output_tokens")]}
        try:
            plan = parse_plan(text)
        except ValueError as e:
            errors = [schema.err("plan_json", None, str(e))]
            attempts.append(dict(rec, status="rejected", errors=errors, plan=None))
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": feedback_prompt(errors)}]
            continue
        if on_plan:
            on_plan(plan, n + 1)
        try:
            new, diffs, summary = ops.apply_plan(spec, plan["ops"], request=brief)
        except ops.OpError as e:
            errors = e.errors
        else:
            errors = validate_targets(new, targets, bodies)
            if not errors:
                attempts.append(dict(rec, status="accepted", errors=[], plan=plan, summary=summary))
                return {"spec": new, "diffs": diffs, "summary": summary, "plan": plan,
                        "attempts": attempts, "text": text, "seed_errors": list(seed_errors)}
        attempts.append(dict(rec, status="rejected", errors=errors, plan=plan))
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": feedback_prompt(errors)}]
    raise PlanFailed("no plan was accepted in %d attempts" % max_attempts, attempts)
