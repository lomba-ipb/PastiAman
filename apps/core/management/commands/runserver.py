import os
import subprocess
from contextlib import ExitStack

from django.conf import settings
from django.contrib.staticfiles.management.commands.runserver import (
    Command as StaticFilesRunserver,
)
from django.core.management.base import CommandError
from django.utils.autoreload import DJANGO_AUTORELOAD_ENV


class Command(StaticFilesRunserver):
    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument(
            "--no-tailwind",
            action="store_true",
            help="Use existing CSS without starting Tailwind.",
        )

    def run(self, **options):
        # The reloader parent owns the watchers across Python restarts.
        if (
            not settings.DEBUG
            or options["no_tailwind"]
            or not options["use_static_handler"]
            or os.environ.get(DJANGO_AUTORELOAD_ENV) == "true"
        ):
            return super().run(**options)

        root = settings.BASE_DIR
        cli = root / ("tailwindcss.exe" if os.name == "nt" else "tailwindcss")
        with ExitStack() as watchers:
            for source in sorted((root / "styles").glob("*.css")):
                if source.name == "theme.css":
                    continue
                output = root / "static" / "css" / f"{source.stem}-tailwind.css"
                # --watch builds immediately and exits when its stdin pipe closes.
                try:
                    watcher = subprocess.Popen(
                        [cli, "--input", source, "--output", output, "--minify", "--watch"],
                        cwd=root,
                        stdin=subprocess.PIPE,
                    )
                except OSError as exc:
                    raise CommandError(
                        f"Cannot start {cli.name}: {exc}. "
                        "See README step 4 or run with --no-tailwind."
                    ) from exc
                watchers.enter_context(watcher)
            return super().run(**options)
