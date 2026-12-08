"""Entry point: `python -m insurtech_gen <name>` or GENERATOR=<name>."""

from __future__ import annotations

import importlib
import logging
import sys

from .config import Settings

GENERATORS = {
    "policy-admin": "policy_admin",
    "claims-app": "claims_app",
    "telematics": "telematics",
    "payment-gateway": "payment_gateway",
    "bordereaux": "bordereaux",
    # operational jobs, not simulators
    "migrate": "migrate",
    "cdc-monitor": "cdc_monitor",
}


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    argv = sys.argv[1:] if argv is None else argv
    settings = Settings()
    name = argv[0] if argv else settings.generator
    if name not in GENERATORS:
        sys.exit(f"usage: insurtech-gen {{{'|'.join(GENERATORS)}}}  (or set GENERATOR)")
    settings.generator = name
    logging.getLogger("insurtech_gen").info("starting %s, chaos=%s", name, settings.chaos)
    importlib.import_module(f".{GENERATORS[name]}", __package__).main(settings)


if __name__ == "__main__":
    main()
