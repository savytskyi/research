"""Optional AI classification of relevant Polymarket candidates (off by default).

Runs only with ``--classify`` and only on markets that already passed the keyword relevance
filter. Each result is cached in pm_classifications keyed on (market, sha256 of the full
resolution rules, model), so a market is re-classified only when its rules text changes.

Uses the Anthropic API, which is metered (paid) — unlike the Polymarket APIs. Requires the
`anthropic` package and a credential (ANTHROPIC_API_KEY or an `ant auth login` profile).
The model's output is only a *suggestion*: suggested drivers land in pm_driver_mappings with
status 'suggested' and need explicit approval in the UI.
"""

from datetime import datetime, timezone
import hashlib
import json
import os

MODEL = os.environ.get("MARKET_INTELLIGENCE_CLASSIFY_MODEL", "claude-opus-5-5")

SCHEMA = {
    "type": "object",
    "properties": {
        "oil_relevance": {"type": "string", "enum": ["high", "medium", "low", "none"]},
        "mechanism": {"type": "string"},
        "direction_if_yes": {
            "type": "string",
            "enum": ["bullish", "bearish", "mixed", "unclear"],
        },
        "suggested_driver": {"type": ["string", "null"]},
        "suggested_catalyst": {"type": ["string", "null"]},
        "ambiguity": {"type": ["string", "null"]},
    },
    "required": [
        "oil_relevance",
        "mechanism",
        "direction_if_yes",
        "suggested_driver",
        "suggested_catalyst",
        "ambiguity",
    ],
    "additionalProperties": False,
}

SYSTEM = (
    "You classify prediction-market contracts for an oil market analyst. Judge only from the "
    "question and its full resolution rules. Say how directly a YES resolution would affect crude "
    "oil supply, flows or prices, the mechanism in one sentence, and the likely direction for oil "
    "prices if YES. Pick suggested_driver only from the provided driver list, or null if none fits. "
    "suggested_catalyst is a short neutral description of the event with its deadline. In ambiguity, "
    'note loose terms in the rules (e.g. undefined "normal", "effective", resolution by consensus '
    "reporting) or null if the rules are precise. Do not estimate probabilities."
)


def rules_hash(text):
    return hashlib.sha256((text or "").encode()).hexdigest()


def classify_markets(db, market_ids, log=print, errors=None, client=None, model=MODEL):
    errors = errors if errors is not None else []
    drivers = {r["name"]: r["id"] for r in db.execute("SELECT id, name FROM drivers")}
    todo = []
    for mid in market_ids:
        m = db.execute(
            "SELECT id, question, rules, group_label, deadline FROM pm_markets WHERE id = ?",
            (mid,),
        ).fetchone()
        h = rules_hash(m["rules"])
        if not db.execute(
            "SELECT 1 FROM pm_classifications WHERE market_id = ? AND rules_hash = ? AND model = ?",
            (mid, h, model),
        ).fetchone():
            todo.append((m, h))
    if not todo:
        log("classify: all candidates cached")
        return 0
    if client is None:
        try:
            import anthropic
        except ImportError:
            errors.append(
                "classify: the anthropic package is not installed (uv sync --locked --no-dev)"
            )
            return 0
        from backend.common.app_settings import load_environment

        load_environment()
        client = anthropic.Anthropic()
    done = 0
    for m, h in todo:
        prompt = (
            f"Drivers: {json.dumps(sorted(drivers))}\n\nEvent: {m['group_label']}\nQuestion: {m['question']}\n"
            f"Deadline: {m['deadline']}\n\nResolution rules:\n{m['rules']}"
        )
        try:
            response = client.messages.create(
                model=model,
                max_tokens=2000,
                system=SYSTEM,
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": SCHEMA},
                },
                messages=[{"role": "user", "content": prompt}],
            )
        except (
            Exception
        ) as e:  # SDK errors vary; record and continue with the next market
            errors.append(f"classify {m['id']}: {type(e).__name__}: {e}")
            continue
        if response.stop_reason == "refusal":
            errors.append(f"classify {m['id']}: refused")
            continue
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            result = json.loads(text)
        except ValueError:
            errors.append(f"classify {m['id']}: invalid JSON")
            continue
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        driver = (
            result.get("suggested_driver")
            if result.get("suggested_driver") in drivers
            else None
        )
        with db:
            db.execute(
                """INSERT OR REPLACE INTO pm_classifications (market_id, rules_hash, model, oil_relevance, mechanism,
                   direction_if_yes, suggested_driver, suggested_catalyst, ambiguity, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    m["id"],
                    h,
                    model,
                    result["oil_relevance"],
                    result.get("mechanism"),
                    result.get("direction_if_yes"),
                    driver,
                    result.get("suggested_catalyst"),
                    result.get("ambiguity"),
                    now,
                ),
            )
            if driver and result["oil_relevance"] in ("high", "medium"):
                db.execute(
                    """INSERT OR IGNORE INTO pm_driver_mappings (market_id, driver_id, source, suggested_catalyst, created_at)
                       VALUES (?,?,'ai',?,?)""",
                    (m["id"], drivers[driver], result.get("suggested_catalyst"), now),
                )
        done += 1
    log(f"classify: {done} markets classified with {model}")
    return done
