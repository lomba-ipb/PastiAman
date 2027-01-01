import os
import subprocess
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings
from django.utils.autoreload import DJANGO_AUTORELOAD_ENV

from .management.commands.runserver import StaticFilesRunserver


@override_settings(DEBUG=True)
class TailwindRunserverTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {DJANGO_AUTORELOAD_ENV: ""}))
        self.serve = self.enterContext(patch.object(StaticFilesRunserver, "run"))
        self.start = self.enterContext(patch("subprocess.Popen"))

    def test_builds_and_watches_each_page_until_server_exits(self):
        root = settings.BASE_DIR
        pages = sorted(
            path.stem for path in (root / "styles").glob("*.css")
            if path.name != "theme.css"
        )
        self.assertTrue({"auth", "homepage", "landing"}.issubset(pages))
        watchers = [MagicMock() for _ in pages]
        self.start.side_effect = watchers

        def serving(**options):
            for watcher in watchers:
                watcher.__enter__.assert_called_once()
                watcher.__exit__.assert_not_called()

        self.serve.side_effect = serving
        call_command("runserver", "8123", "--noreload")
        self.serve.assert_called_once()
        self.assertEqual(self.start.call_count, len(pages))
        for page, call, watcher in zip(pages, self.start.call_args_list, watchers):
            cli, *args = call.args[0]
            self.assertEqual(cli.parent, root)
            self.assertEqual(
                args,
                [
                    "--input", root / "styles" / f"{page}.css",
                    "--output", root / "static" / "css" / f"{page}-tailwind.css",
                    "--minify", "--watch",
                ],
            )
            self.assertEqual(call.kwargs["stdin"], subprocess.PIPE)
            watcher.__exit__.assert_called_once()

    def test_only_reloader_parent_starts_watchers(self):
        call_command("runserver")
        self.start.assert_called()
        self.start.reset_mock()
        os.environ[DJANGO_AUTORELOAD_ENV] = "true"
        call_command("runserver")
        self.start.assert_not_called()
        self.assertEqual(self.serve.call_count, 2)

    def test_skip_when_disabled_or_not_serving_debug_static_files(self):
        call_command("runserver", "--no-tailwind")
        call_command("runserver", "--nostatic")
        with self.settings(DEBUG=False, ALLOWED_HOSTS=["localhost"]):
            call_command("runserver")
        self.start.assert_not_called()
        self.assertEqual(self.serve.call_count, 3)

    def test_startup_failure_closes_previous_watchers_and_explains_opt_out(self):
        watcher = MagicMock()
        self.start.side_effect = [watcher, FileNotFoundError("missing CLI")]
        with self.assertRaisesMessage(CommandError, "--no-tailwind"):
            call_command("runserver")
        watcher.__exit__.assert_called_once()
        self.serve.assert_not_called()
