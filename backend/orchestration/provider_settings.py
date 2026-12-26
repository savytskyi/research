"""JSON interface for the Administration settings page."""

import argparse
import json
import re

from backend.common import data_providers as controls
from backend.common.paths import ROOT
from backend.common.redaction import redact_sensitive_text


def _report(root):
    try:
        return json.loads((root / "reports/source_status.json").read_text()).get(
            "sources", []
        )
    except (OSError, ValueError):
        return []


def summary(root=ROOT):
    saved, env = controls.permission_overrides(root), controls.environment(root)
    report = {row["id"]: row for row in _report(root)}
    providers = []
    registry = controls.registry()
    secrets = {
        env.get(key)
        for row in registry.values()
        for key in row["credentials"] + row.get("optional_credentials", [])
    }
    secrets.update(
        value
        for key, value in env.items()
        if value
        and len(value) >= 8
        and re.search(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", key, re.I)
    )
    for provider, row in registry.items():
        on, basis = controls.switch(provider, saved, env)
        keys = row["credentials"] + row.get("optional_credentials", [])
        sources = []
        for source in dict.fromkeys(row["sources"] + row.get("related_sources", [])):
            state = report.get(source) or {}
            error = (state.get("last_failure") or {}).get("reason")
            sources.append(
                dict(
                    id=source,
                    name=state.get("name", source),
                    status=state.get("health"),
                    lastSuccess=state.get("last_success"),
                    error=redact_sensitive_text(
                        error, secrets, include_environment=True
                    )[:300]
                    if error
                    else None,
                )
            )
        providers.append(
            dict(
                id=provider,
                name=row["name"],
                datasets=row["datasets"],
                integration=row["integration"],
                classification=row["classification"],
                rights=row["rights"],
                official=row["official"],
                terms=row.get("terms"),
                contact=row.get("contact"),
                licenseNote=row.get("license_note"),
                status=row.get("status"),
                configurable=not row.get("metadata_only", False),
                enabled=on,
                basis=basis,
                override=saved.get(provider) if saved is not None else None,
                credentials=[
                    dict(
                        name=key,
                        configured=bool((env.get(key) or "").strip()),
                        optional=key not in row["credentials"],
                    )
                    for key in keys
                ],
                sources=sources,
            )
        )
    return providers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("list", "set", "disabled-sources", "enabled", "restore")
    )
    parser.add_argument("id", nargs="?")
    parser.add_argument("value", nargs="?", choices=("true", "false", "default"))
    args = parser.parse_args()
    try:
        if args.action == "set":
            if args.value is None:
                parser.error("A setting is required")
            controls.set_override(
                args.id, {"true": True, "false": False, "default": None}[args.value]
            )
        elif args.action == "restore":
            if args.id is None or args.value is not None:
                parser.error(
                    "Supply the path to the complete replacement settings file"
                )
            controls.restore_overrides(args.id)
    except controls.ProviderSettingsError as error:
        parser.exit(1, f"{error}\n")
    if args.action == "enabled":
        if args.id not in controls.registry():
            parser.error("Choose a known provider")
        print(json.dumps(controls.enabled(args.id)))
    elif args.action == "disabled-sources":
        print(json.dumps(sorted(controls.disabled_sources())))
    else:
        print(json.dumps(summary()))


if __name__ == "__main__":
    main()
