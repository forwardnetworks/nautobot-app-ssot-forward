"""Manual offline export of Nautobot inventory (feature-flagged)."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from forward_nautobot.composition_root import DATUM_EXPORT_SETTING as SETTING
from forward_nautobot.composition_root import datum_export_enabled
from forward_nautobot.composition_root import export_datum_bundle as export_bundle


class Command(BaseCommand):
    help = "Write the Nautobot inventory to an offline bundle file."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True, help="Bundle file to write or update.")
        parser.add_argument("--dry-run", action="store_true", help="Show the diff, write nothing.")

    def handle(self, *args, **options):
        if not datum_export_enabled():
            raise CommandError(
                f"Export is disabled. Set PLUGINS_CONFIG['forward_nautobot']['{SETTING}'] = True."
            )
        summary = export_bundle(options["output"], dry_run=options["dry_run"])
        self.stdout.write(json.dumps(summary, indent=2, sort_keys=True))
