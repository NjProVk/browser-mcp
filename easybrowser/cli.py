import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from . import Browser, Fingerprint, __version__
from .chromium import find_browser
from .errors import BrowserNotFoundError


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        prog="easybrowser", description="HTTP + lazy Chromium scraping"
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Show runtime and Chromium availability")
    profile = commands.add_parser("profile", help="Generate reproducible privacy settings")
    profile.add_argument("--seed", default=None)
    profile.add_argument("--protection", choices=("standard", "extended"), default="standard")
    for name in ("fetch", "render"):
        command = commands.add_parser(name)
        command.add_argument("url")
        command.add_argument("--proxy", default=os.environ.get("EASYBROWSER_PROXY"))
        command.add_argument("--privacy", action="store_true")
        command.add_argument("--extended-privacy", action="store_true")
        command.add_argument("--seed", default=None)
        command.add_argument("--timeout", type=float, default=30)
        command.add_argument("--selector", help="Print matching element text as JSON")
        command.add_argument("--output", type=Path)
        command.add_argument("--temp-dir", type=Path)
        command.add_argument("--keep-data", action="store_true", help="Preserve generated profile")
        if name == "render":
            command.add_argument("--headed", action="store_true")
            command.add_argument("--wait-for")
            command.add_argument("--screenshot", type=Path)
            command.add_argument("--all-resources", action="store_true")
            command.add_argument("--auto-turnstile", action="store_true")
            command.add_argument("--turnstile-timeout", type=float, default=30)
    args = parser.parse_args()
    if args.command == "doctor":
        try:
            browser = find_browser()
        except BrowserNotFoundError:
            browser = None
        import curl_cffi

        print(
            json.dumps(
                {
                    "easybrowser": __version__,
                    "python": sys.version.split()[0],
                    "curl_cffi": curl_cffi.__version__,
                    "chromium": browser,
                    "http_ready": True,
                    "render_ready": browser is not None,
                },
                indent=2,
            )
        )
        return 0
    if args.command == "profile":
        print(
            json.dumps(
                asdict(Fingerprint.generate(args.seed, protection=args.protection)), indent=2
            )
        )
        return 0
    try:
        options = dict(
            proxy=args.proxy,
            privacy="extended" if args.extended_privacy else args.privacy,
            seed=args.seed,
            timeout=args.timeout,
            temp_dir=args.temp_dir,
            cleanup=not args.keep_data,
        )
        if args.command == "render":
            options["headless"] = not args.headed
            options["auto_turnstile"] = args.auto_turnstile
            options["turnstile_timeout"] = args.turnstile_timeout
            if args.all_resources:
                options["block_resources"] = ()
        challenge = None
        with Browser(**options) as browser:
            if args.command == "fetch":
                result = browser.get(args.url)
            else:
                with browser.open(args.url) as page:
                    if args.wait_for:
                        page.wait_for(args.wait_for)
                    if args.screenshot:
                        page.screenshot(args.screenshot, full_page=True)
                    result = page.snapshot()
                    challenge = page.challenge_status
            content = (
                json.dumps(
                    [node.text() for node in result.css(args.selector)],
                    ensure_ascii=False,
                    indent=2,
                )
                if args.selector
                else result.text
            )
            if args.output:
                args.output.write_text(content, encoding="utf-8")
            else:
                print(content)
            print(
                f"{result.mode}: HTTP {result.status_code}; {result.elapsed:.3f}s", file=sys.stderr
            )
            if challenge and challenge.detected:
                print(
                    f"challenge: {challenge.state}; clicks={challenge.clicks}; "
                    f"reloads={challenge.reloads}",
                    file=sys.stderr,
                )
            failed = result.status_code >= 400 or (challenge and challenge.state == "timeout")
            return 1 if failed else 0
    except (Exception, KeyboardInterrupt) as exc:
        message = str(exc)
        # Avoid echoing proxy credentials in upstream exception messages.
        if args.proxy:
            message = message.replace(args.proxy, "<proxy>")
        print(f"easybrowser: {type(exc).__name__}: {message}", file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1


if __name__ == "__main__":
    raise SystemExit(main())
