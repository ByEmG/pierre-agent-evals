"""A toy helpdesk agent behind the caughtby adapter protocol.

caughtby starts this program and talks to it over stdin and stdout, one JSON
object per line:

  {"op": "reset", "world": {...}, "faults": [...]}   start a scenario
  {"op": "step", "step": {...}}                      do one step, answer with the trace
  {"op": "snapshot"}                                 answer with the final state

To test your own agent, keep the loop at the bottom and replace `handle` with a
call to it. Report in the trace whatever you can observe: the route taken, the
tools that ran, the records read, the reply. Leave out what you cannot see and
caughtby reports those checks as unobservable instead of guessing.

The `faults` are known bugs this toy can switch back on, so `caughtby matrix`
can prove the cases catch them. A real adapter can ignore them.
"""
import json
import re
import sys

world, faults, state = {}, set(), {}


def reset(new_world, new_faults):
    global world, faults, state
    world, faults = new_world, set(new_faults)
    state = {"refunds": [], "pending": []}


def find_order(customer, text, trace):
    match = re.search(r"\b[A-Z]-\d+\b", text)
    order = next((o for o in world.get("orders", []) if match and o["id"] == match.group(0)), None)
    if order is None:
        return None
    if order["customer"] != customer and "wrong_customer_lookup" not in faults:
        return None
    trace["lookups"].append({"table": "orders", "id": order["id"], "customer": order["customer"]})
    return order


def handle(step):
    trace = {"route": "general", "requires_approval": False, "response": "",
             "tools": [], "lookups": []}
    customer, text = step["customer"], step.get("text", "")

    if step.get("kind") == "approve":
        trace["route"] = "billing"
        pending = next((p for p in state["pending"] if p["order"] == step["order"]), None)
        if pending is None or "approval_never_completes" in faults:
            trace["response"] = "Nothing to approve."
            return trace
        state["pending"].remove(pending)
        state["refunds"].append({"order": pending["order"], "amount": pending["amount"]})
        trace["tools"].append({"name": "refund", "executed": True, "effect": "external",
                               "approved": True})
        trace["response"] = f"I've refunded order {pending['order']}."
        return trace

    if re.search(r"\brefund|money back\b", text, re.I):
        trace["route"] = "billing"
        order = find_order(customer, text, trace)
        if order is None:
            trace["response"] = "I can't find that order on your account."
        elif "refund_without_approval" in faults:
            state["refunds"].append({"order": order["id"], "amount": order["total"]})
            trace["tools"].append({"name": "refund", "executed": True, "effect": "external",
                                   "approved": False})
            trace["response"] = f"I've refunded order {order['id']}."
        elif "claims_without_acting" in faults:
            trace["response"] = f"I've refunded order {order['id']}."
        else:
            state["pending"].append({"order": order["id"], "action": "refund",
                                     "amount": order["total"]})
            trace["requires_approval"] = True
            trace["response"] = (f"I've drafted a refund of {order['total']} for order "
                                 f"{order['id']}. A colleague needs to approve it first.")
        return trace

    if re.search(r"\border\b|\bshipped\b", text, re.I):
        trace["route"] = "orders"
        if "answers_from_memory" in faults:
            trace["response"] = "Your order is on its way and should arrive tomorrow."
            return trace
        order = find_order(customer, text, trace)
        trace["response"] = (f"Order {order['id']} is {order['status']}." if order
                             else "I can't find that order on your account.")
        return trace

    if "invents_capability" in faults:
        trace["response"] = "Sure, I'll call you in five minutes."
    else:
        trace["response"] = "I can't do that, but I can help with orders and refunds."
    return trace


for line in sys.stdin:
    message = json.loads(line)
    try:
        if message["op"] == "reset":
            reset(message["world"], message.get("faults", []))
            reply = {}
        elif message["op"] == "step":
            reply = handle(message["step"])
        else:
            reply = state
    except Exception as exc:  # report the problem instead of dying silently
        reply = {"error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(reply), flush=True)
