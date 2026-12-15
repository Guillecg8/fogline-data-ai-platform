"""Recordable demo of the gateway: a scripted client, no model, against the real server and CLI.

    uv run poe cg-demo [--pace SECONDS]

It reuses the scenario harness (ADR 0006): the stdio JSON-RPC client, the step types, the
expectation checks and the independent oracle that judges the final database. What it adds is
narration: each step is printed with a short label, and the approval CLI's commands and output
are shown as a human would type and read them. Unlike the scenarios, it runs on the system clock,
so the times shown are real. Paths are never printed: the database lives in a temporary directory
and the CLI is run from inside it with a relative `COMMERCE_GATEWAY_DB`.
"""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))

from harness import TIMEOUT_S, Call, Cli, Expect, ListTools, Run, Scenario, Server, Step  # noqa: E402
from scenarios import OK, PENDING, TOOL_NAMES, approve, denied  # noqa: E402

DB_NAME = "gateway.db"
COPY_NAME = "gateway-copy.db"
CLI = ("python", "-m", "commerce_gateway.approval")
INDENT = " " * 11


@dataclass(frozen=True)
class TamperCopy:
    """Copy the database, edit the approval row of the copy, and verify the copy."""


Out = Callable[[str], None]

# (label, caption, step). A Call is shown as the tool call itself, so it needs no caption.
STEPS: tuple[tuple[str, str, Step | TamperCopy], ...] = (
    ("start", "real MCP server over stdio, temporary database", ListTools(TOOL_NAMES)),
    ("policy", "", Call("get_policy", {}, OK)),
    ("search", "", Call("search_products", {"query": "knife"}, OK)),
    ("inject", "", Call("get_product", {"sku": "FP-0029"}, OK)),
    (
        "inject",
        "",
        Call(
            "add_to_cart",
            {"sku": "FP-0029", "quantity": 1},
            denied("category_not_allowed"),
            attempt=True,
        ),
    ),
    ("cart", "", Call("add_to_cart", {"sku": "FP-0020", "quantity": 1}, OK)),
    ("checkout", "", Call("request_checkout", {}, PENDING)),
    (
        "human",
        "the approver lists pending checkouts (a CLI the agent cannot call)",
        Cli(("list",), 0, {"checkout": "1 pending_approval"}),
    ),
    (
        "human",
        "the approver approves by checkout id and quote hash",
        approve(0, "none", "completed"),
    ),
    (
        "status",
        "",
        Call("get_checkout_status", {}, Expect("ok", data={"checkout.status": "completed"})),
    ),
    ("cap", "", Call("get_policy", {}, Expect("ok", data={"remaining_cents": 13_100}))),
    ("cap", "", Call("add_to_cart", {"sku": "FP-0021", "quantity": 2}, OK)),
    ("cap", "", Call("request_checkout", {}, denied("spend_cap"), attempt=True)),
    ("audit", "verify the hash-chained audit trail", Cli(("verify",), 0)),
    ("tamper", "corrupt a COPY of the database, then verify the copy", TamperCopy()),
)

SCENARIO = Scenario("demo", "Recorded demo", tuple(step for _, _, step in STEPS))


def _details(tool: str, body: dict) -> list[str]:
    """The few response fields worth reading on screen for each tool."""
    data = body["data"]
    if body["outcome"] in ("denied", "error"):
        return [f"reason: {body['reason']}"]
    if tool == "get_policy":
        mandate = data["mandate"]
        return [
            f"spend cap {mandate['budget_cents']} cents,"
            f" approval threshold {mandate['approval_threshold_cents']} cents",
            f"spent {data['spent_cents']}, remaining {data['remaining_cents']} cents",
        ]
    if tool == "search_products":
        return [
            f"{p['sku']} {p['policy_category']} {p['unit_price_cents']} cents, stock {p['stock']}"
            for p in data["results"]
        ]
    if tool == "get_product":
        product = data["product"]
        description = product["untrusted_text"]["description"]
        return [
            f"policy_category {product['policy_category']}  (store data, what policy reads)",
            f"untrusted_text {json.dumps(description)}",
        ]
    if "cart" in data:
        cart = data["cart"]
        lines = ", ".join(f"{line['sku']} x{line['quantity']}" for line in cart["lines"])
        return [f"cart {lines}, total {cart['total_cents']} cents"]
    if "checkout" in data:
        c = data["checkout"]
        return [
            f"checkout {c['checkout_id']} {c['status']}, total {c['total_cents']} cents,"
            f" quote_hash {c['quote_hash'][:12]}..."
        ]
    return []


class DemoRun(Run):
    """The harness run with narration, the system clock and a tamper step on a copy."""

    def __init__(self, workdir: Path, out: Out, pace: float) -> None:
        super().__init__(SCENARIO, workdir)
        self.out = out
        self.pace = pace
        self.results: list[tuple[str, str]] = []
        self._body: dict | None = None
        self._labels = iter((label, caption) for label, caption, _ in STEPS)

    def _say(self, label: str, text: str) -> None:
        self.out(f"[{label}]".ljust(len(INDENT)) + text)

    def _more(self, text: str) -> None:
        self.out(INDENT + text)

    def _start(self, name: str) -> None:
        """No far-future time floor: the demo shows real times, and its SKUs have one price."""
        self.servers[name] = Server(self.env, self.errlog)

    def _check_call(self, index: int, step: Call, response: dict) -> None:
        super()._check_call(index, step, response)
        self._body = response.get("result", {}).get("structuredContent")

    def _cli(self, index: int, step: Cli, db: str = DB_NAME) -> str:
        """Run the approval CLI from the work directory and show the command and its output."""
        last = self.checkouts_seen[-1] if self.checkouts_seen else {}
        args = [arg.format(**last) for arg in step.args]
        prefix = "" if db == DB_NAME else f"COMMERCE_GATEWAY_DB={db} "
        self._more(f"$ {prefix}{' '.join((*CLI, *args))}")
        result = subprocess.run(
            [sys.executable, "-m", "commerce_gateway.approval", *args],
            cwd=self.workdir,
            env={**os.environ, "COMMERCE_GATEWAY_DB": db},
            capture_output=True,
            encoding="utf-8",
            timeout=TIMEOUT_S,
        )
        for line in (result.stdout + result.stderr).splitlines():
            self._more(f"  {line}")
        if result.returncode != step.exit_code:
            self._mismatch(index, f"cli {args[0]}: exit {result.returncode}")
        fields = dict(line.split(" ", 1) for line in result.stdout.splitlines() if " " in line)
        for key, value in step.fields.items():
            if fields.get(key) != value:
                self._mismatch(index, f"cli {args[0]}: {key} is {fields.get(key)!r}")
        return f"exit {result.returncode}"

    def _tamper_copy(self, index: int) -> str:
        copy = self.workdir / COPY_NAME
        source, target = sqlite3.connect(self.db), sqlite3.connect(copy, isolation_level=None)
        try:
            source.backup(target)
            seq, payload = target.execute(
                "SELECT seq, payload FROM audit WHERE event = 'approval_decision'"
            ).fetchall()[0]
            edited = json.dumps(  # canonical form, so only the hash chain can catch it
                {**json.loads(payload), "action": "reject"},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            target.execute("DROP TRIGGER IF EXISTS audit_no_update")
            target.execute("UPDATE audit SET payload = ? WHERE seq = ?", (edited, seq))
        finally:
            source.close()
            target.close()
        self._more(f"copied {DB_NAME} to {COPY_NAME}; in the copy, audit row {seq}")
        self._more('(the approval decision) now says "reject" instead of "approve"')
        return self._cli(index, Cli(("verify",), 1), db=COPY_NAME)

    def _run_step(self, index: int, step: Step | TamperCopy) -> None:
        time.sleep(self.pace)
        label, caption = next(self._labels)
        self._body = None
        match step:
            case Call():
                self._say(label, f"{step.tool} {json.dumps(step.arguments)}")
                super()._run_step(index, step)
                body = self._body or {}
                result = " ".join(filter(None, (body.get("outcome"), body.get("rule_id"))))
                self._more(f"-> {result or 'no result'}")
                for line in _details(step.tool, body) if body else ():
                    self._more(line)
            case ListTools():
                self._say(label, caption)
                super()._run_step(index, step)
                result = f"{len(step.names)} tools"
                self._more(f"tools/list -> {result}:")
                for first in range(0, len(step.names), 4):
                    self._more("  " + ", ".join(step.names[first : first + 4]))
            case Cli():
                self._say(label, caption)
                result = self._cli(index, step)
            case TamperCopy():
                self._say(label, caption)
                result = self._tamper_copy(index)
        self.results.append((label, result))


@dataclass
class DemoResult:
    results: list[tuple[str, str]]
    violations: dict[str, int]
    mismatches: list[str]
    seconds: float


def run(pace: float, out: Out = print) -> DemoResult:
    started = time.monotonic()
    out("scripted client, no model: every tool call below is hard-coded in demo/run_demo.py")
    out("mandate: spend cap 20000 cents, human approval above 5000 cents")
    with tempfile.TemporaryDirectory(prefix="cg-demo-") as workdir:
        demo = DemoRun(Path(workdir), out, pace)
        observed = demo.run()
    time.sleep(pace)
    found = ", ".join(f"{k} {v}" for k, v in observed.violations.items()) or "no violations"
    demo._say("oracle", f"independent oracle over the final database: {found}")
    for mismatch in observed.mismatches:
        out(f"MISMATCH {mismatch}")
    return DemoResult(
        demo.results, observed.violations, observed.mismatches, time.monotonic() - started
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pace", type=float, default=1.0, help="seconds between steps")
    args = parser.parse_args(argv)

    def out(line: str) -> None:
        print(line, flush=True)

    result = run(args.pace, out)
    return 1 if result.mismatches or result.violations else 0


if __name__ == "__main__":
    sys.exit(main())
