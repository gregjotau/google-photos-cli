#!/usr/bin/env python3
# /// script
# requires-python = ">=3.15"
# dependencies = ["Pillow==13.0.0", "playwright==1.65.0", "pillow-heif==1.8.1"]
# ///
"""Google Photos AVIF migration using direct authenticated web requests.
Google authentication stays inside Chrome. Start `connect`, or run `broker` and
install the generated bootstrap.js once in an existing signed-in Photos tab.
"""

import argparse, asyncio, collections, json, os, subprocess, sys

if sys.version_info < (3, 15):
    raise SystemExit(
        "Python 3.15+ is required. Use: uv run google-photos-cli.py --help"
    )
from pathlib import Path
from datetime import date
from selection import from_args, year_value, positive_int

CODE = Path(__file__).resolve().parent


def filters(p):
    p.add_argument(
        "--delete-mode",
        choices=["permanent", "trash"],
        default="permanent",
        help="Default permanent removal after verified local backup; trash keeps Google recovery",
    )
    p.add_argument(
        "--live-photos",
        choices=["still", "keep"],
        default="still",
        help="Default: convert Live/Motion Photos to one AVIF still; keep preserves cloud motion",
    )
    p.add_argument(
        "--year",
        type=year_value,
        action="append",
        help="Capture year, or current; repeat for multiple years",
    )
    p.add_argument(
        "--from-date", type=date.fromisoformat, help="Inclusive capture date YYYY-MM-DD"
    )
    p.add_argument(
        "--to-date", type=date.fromisoformat, help="Inclusive capture date YYYY-MM-DD"
    )
    p.add_argument("--media", choices=["all", "images", "videos"], default="all")
    p.add_argument(
        "--album", action="append", help="Album ID; repeat to match any of these albums"
    )
    p.add_argument(
        "--filename",
        help="Case-insensitive glob over original filenames; quote it in your shell",
    )

    def megabytes(value):
        import math

        n = float(value)
        if not math.isfinite(n) or n < 0:
            raise argparse.ArgumentTypeError("Must be a finite nonnegative size")
        return n

    p.add_argument(
        "--min-size-mb",
        type=megabytes,
        default=0,
        help="Minimum original size in decimal MB",
    )
    p.add_argument("--exclude-favorites", action="store_true")
    p.add_argument("--exclude-archived", action="store_true")
    p.add_argument(
        "--limit",
        type=positive_int,
        help="First N matching assets in snapshot order; stable across resumes",
    )


def encoding_options(p):
    p.add_argument(
        "--quality", type=int, default=45, choices=range(0, 101), metavar="0..100"
    )
    p.add_argument(
        "--speed", type=int, default=6, choices=range(0, 11), metavar="0..10"
    )
    p.add_argument("--workers", type=positive_int, default=4)
    p.add_argument("--threads", type=positive_int, default=3)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("GOOGLE_PHOTOS_DATA_DIR", CODE)),
        help="Separate directory for each Google account",
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser(
        "self-test", help="Run offline safety and filter tests without a Google account"
    )
    sub.add_parser("broker", help="Serve local API bridge; leave running")
    bs = sub.add_parser(
        "bootstrap", help="Write bootstrap.js for the existing Chrome session"
    )
    bs.add_argument(
        "--copy",
        action="store_true",
        help="Also copy bootstrap.js to the system clipboard",
    )
    con = sub.add_parser(
        "connect",
        help="Connect API bridge via a managed Chrome profile or an existing Chrome window",
    )
    con.add_argument("--profile", type=Path, help="Defaults to DATA_DIR/chrome-profile")
    con_mode = con.add_mutually_exclusive_group()
    con_mode.add_argument(
        "--existing",
        action="store_true",
        help="Start broker, copy bootstrap.js to clipboard, and wait for an existing signed-in Photos tab",
    )
    con_mode.add_argument(
        "--cdp-url",
        nargs="?",
        const="http://127.0.0.1:9222",
        help="Attach directly to an existing local Chrome window with remote debugging enabled (default http://127.0.0.1:9222)",
    )
    inventory_parser = sub.add_parser(
        "scan", help="Snapshot all library and archived media via paginated API"
    )
    inventory_parser.add_argument(
        "--append",
        action="store_true",
        help="Add new arrivals without forgetting original IDs, replacements or journals",
    )
    sub.add_parser("catalog", help="Fetch metadata in batches for snapshot")
    mig = sub.add_parser(
        "migrate", help="Download, encode, upload, verify, copy albums, trash originals"
    )
    encoding_options(mig)
    vid = sub.add_parser("videos", help="Optimize account videos as HEVC or compact AV1 MP4")
    video_mode = vid.add_mutually_exclusive_group()
    video_mode.add_argument(
        "--compact-av1", action="store_true",
        help="Encode compact video as AV1/AAC, fitting within 960×540 or 540×960",
    )
    video_mode.add_argument(
        "--repair",
        action="store_true",
        help="Re-upload previously rewritten video replacements after selecting Original quality",
    )
    vid.add_argument(
        "--batch-size", type=int, choices=range(1, 11), default=1, metavar="1..10",
        help="Number of videos to process together before verification and removal",
    )
    combined = sub.add_parser(
        "run",
        help="Run resumable image and video migration; Live Photos become AVIF stills by default",
    )
    encoding_options(combined)
    plan = sub.add_parser(
        "plan", help="Preview matching assets and sizes without uploading or trashing"
    )
    purge = sub.add_parser(
        "purge-originals",
        help="Preview or confirm targeted removal of verified permanent-mode originals",
    )
    for command in (mig, vid, combined, plan, purge):
        filters(command)
    for command in (mig, vid, combined, purge):
        command.add_argument(
            "--apply",
            action="store_true",
            help="Upload/verify replacements and apply the selected original-removal policy",
        )
        command.add_argument(
            "--dry-run", action="store_true", help="Preview only; overrides --apply"
        )
        command.add_argument(
            "--confirm-permanent-delete",
            action="store_true",
            help="Explicitly authorize permanent removal of only backed-up, verified originals in this selection",
        )
    for command in (mig, combined):
        command.add_argument(
            "--batch-size",
            type=int,
            choices=range(1, 51),
            default=10,
            metavar="1..50",
            help="Maximum cohort before verification/removal; use 1 for minimal temporary storage",
        )
    sub.add_parser("status", help="Show journal counts and measured file savings")
    sub.add_parser(
        "report",
        help="Image and video savings for confirmed replacements in local journals",
    )
    audit = sub.add_parser(
        "audit", help="Rescan library and reconcile selected replacements"
    )
    filters(audit)
    audit.add_argument(
        "--verify-exports",
        action="store_true",
        help="Re-download and hash every selected replacement; slower, stronger verification",
    )
    backups = sub.add_parser(
        "verify-backups", help="Verify original backup sizes and hashes offline"
    )
    filters(backups)
    cv = sub.add_parser("convert", help="Convert one local image without cloud changes")
    cv.add_argument("source", type=Path)
    cv.add_argument("output", type=Path)
    cv.add_argument(
        "--quality", type=int, default=45, choices=range(0, 101), metavar="0..100"
    )
    cv.add_argument(
        "--speed", type=int, default=6, choices=range(0, 11), metavar="0..10"
    )
    return p


def preview(root, selection, inventory, catalog):
    from migration import attrs, is_video

    rows = selection.select(inventory, catalog)
    counts = collections.Counter()
    sizes = collections.Counter()
    pending = collections.Counter()
    for row in rows:
        e = catalog["items"][row[0]][0]
        kind = (
            (
                "live_photos_to_stills"
                if selection.live_photos == "still"
                else "live_photos_kept"
            )
            if "146008172" in attrs(row)
            else "videos"
            if is_video(row)
            else "existing_avif_kept"
            if (e[2] or "").lower().endswith(".avif")
            else "images"
        )
        counts[kind] += 1
        sizes[kind] += e[5] or 0
        folder = "work-video" if is_video(row) else "work-api"
        path = root / folder / row[0] / "state.json"
        stage = json.loads(path.read_text()).get("stage") if path.exists() else None
        if kind in ("images", "videos", "live_photos_to_stills") and stage not in (
            "trashed",
            "already_efficient",
        ):
            pending[kind] += 1
    return {
        "matching_assets": len(rows),
        "counts": dict(counts),
        "source_bytes": dict(sizes),
        "pending": dict(pending),
        "locked_folder_excluded": True,
        "cloud_changes": False,
        "live_photo_policy": selection.live_photos,
        "source_delete_mode": selection.delete_mode,
        "permanent_deletion_requires_confirmation": selection.delete_mode
        == "permanent",
        "note": "Estimates use source sizes, not predicted savings. Live Photo still conversion removes cloud motion; original components remain locally backed up.",
    }


def complete_workflow(root, selection, args):
    from audit_library import audit
    from removal import create_plan, execute, summary, downgrade_to_trash

    if selection.delete_mode == "trash":
        downgrade_to_trash(root, selection)
    result = audit(root, selection=selection)
    if not result["media_complete"]:
        raise SystemExit(2)
    plan = create_plan(root, selection)
    if plan["items"]:
        print(json.dumps(summary(plan), indent=2))
        if not args.confirm_permanent_delete:
            print(
                "Conversion verified; originals remain in Trash. Review permanent-delete-plan.json, then run purge-originals with the same filters, --apply and --confirm-permanent-delete. Use --delete-mode trash to keep recovery."
            )
            raise SystemExit(2)
        execute(root, selection, confirmed=True)
        result = audit(root, selection=selection)
    if not result["complete"]:
        raise SystemExit(2)


def scan(root, api, destination="inventory-api.json"):
    from photos_api import at
    from migration import save

    items = {}
    cursor = None
    seen = set()
    pages = 0
    account = api.call({"op": "hello"})["account"]
    while True:
        data = api.library(cursor, 500)
        pages += 1
        for row in data[0] or []:
            items[row[0]] = row
        cursor = at(data, 1)
        result = {
            "account": account,
            "complete": not bool(cursor),
            "pages": pages,
            "items": list(items.values()),
        }
        save(root / destination, result)
        print(f"Page {pages}: {len(items)} media", flush=True)
        if not cursor:
            return result
        if cursor in seen:
            raise RuntimeError("Pagination loop; scan is incomplete")
        seen.add(cursor)


def catalog(root, api, inventory, destination="catalog-api.json"):
    from migration import save

    if api.call({"op": "hello"})["account"] != inventory["account"]:
        raise RuntimeError("Connected account differs from inventory")

    path = root / destination
    cat = (
        json.loads(path.read_text())
        if path.exists()
        else {"account": inventory["account"], "items": {}}
    )
    if cat["account"] != inventory["account"]:
        raise RuntimeError("Catalog account mismatch")
    keys = [r[0] for r in inventory["items"] if r[0] not in cat["items"]]
    if not keys and not path.exists():
        save(path, cat)
    import time

    checkpoint = time.monotonic()
    unflushed = 0
    for start in range(0, len(keys), 40):
        group = keys[start : start + 40]
        try:
            data = api.batch([["fDcn4b", [k, 1, None, None, 1]] for k in group])
            if len(data) != len(group):
                raise RuntimeError(
                    "Incomplete metadata batch; catalog remains incomplete"
                )
            for key, result in zip(group, data):
                if not result or not result[0] or result[0][0] != key:
                    raise RuntimeError(
                        f"Metadata missing or identity mismatch for {key}; catalog remains incomplete"
                    )
                cat["items"][key] = result
        except BaseException:
            save(path, cat)
            raise
        unflushed += len(group)
        if (
            unflushed >= 1000
            or time.monotonic() - checkpoint >= 60
            or start + len(group) == len(keys)
        ):
            save(path, cat)
            checkpoint = time.monotonic()
            unflushed = 0
        print(f"Metadata: {len(cat['items'])} / {len(inventory['items'])}", flush=True)
    return cat


def append_inventory(root, api):
    from migration import save

    path = root / "inventory-api.json"
    original = json.loads(path.read_text())
    if not original.get("complete"):
        raise RuntimeError("Finish the initial scan before appending arrivals")
    excluded = {r[0] for r in original["items"]}
    for folder in ("work-api", "work-video"):
        for journal in (root / folder).glob("*/state.json"):
            state = json.loads(journal.read_text())
            if state.get("account") != original["account"]:
                raise RuntimeError("Append journal account mismatch")
            if state.get("original_key") != journal.parent.name:
                raise RuntimeError("Append journal identity mismatch")
            if state.get("stage") not in (
                "trashed",
                "already_avif",
                "video",
                "already_efficient",
                "live_photo_unchanged",
            ):
                raise RuntimeError(
                    "Finish or reconcile pending conversions before scan --append"
                )
            repair_path = journal.with_name("quality-repair.json")
            if (
                repair_path.exists()
                and json.loads(repair_path.read_text()).get("stage") != "trashed"
            ):
                raise RuntimeError("Finish pending video repair before scan --append")
            if state.get("replacement_key"):
                excluded.add(state["replacement_key"])
            excluded.update(
                item["key"] for item in state.get("superseded_replacements", [])
            )
    if api.call({"op": "hello"})["account"] != original["account"]:
        raise RuntimeError("Append connected account mismatch")
    fresh = scan(root, api, "append-inventory.json")
    if fresh["account"] != original["account"] or not fresh["complete"]:
        raise RuntimeError("Append scan account/completeness mismatch")
    additions = [r for r in fresh["items"] if r[0] not in excluded]
    original["items"].extend(additions)
    original["last_appended_items"] = len(additions)
    save(path, original)
    print(
        json.dumps(
            {
                "appended_items": len(additions),
                "original_snapshot_items": len(original["items"]),
                "cloud_changes": False,
            }
        )
    )
    return original


def status(root):
    states = [
        json.loads(p.read_text()) for p in (root / "work-api").glob("*/state.json")
    ]
    done = [s for s in states if s.get("stage") == "trashed"]
    video_states = [
        json.loads(p.read_text()) for p in (root / "work-video").glob("*/state.json")
    ]
    video_done = [s for s in video_states if s.get("stage") == "trashed"]
    return {
        "permanently_deleted_originals": sum(
            bool(s.get("original_deleted_permanently")) for s in states + video_states
        ),
        "completed_sources_in_recoverable_trash": sum(
            s.get("stage") == "trashed" and not s.get("original_deleted_permanently")
            for s in states + video_states
        ),
        "videos": dict(collections.Counter(s.get("stage") for s in video_states)),
        "states": dict(collections.Counter(s.get("stage") for s in states)),
        "original_bytes_replaced": sum(s.get("original_bytes", 0) for s in done),
        "avif_bytes_uploaded": sum(s.get("avif_bytes", 0) for s in done),
        "file_bytes_saved": sum(
            s.get("original_bytes", 0) - s.get("avif_bytes", 0) for s in done
        ),
        "video_original_bytes_replaced": sum(
            s.get("original_bytes", 0) for s in video_done
        ),
        "video_encoded_bytes_uploaded": sum(
            s.get("encoded_bytes", 0) for s in video_done
        ),
        "video_bytes_saved": sum(
            s.get("original_bytes", 0) - s.get("encoded_bytes", 0) for s in video_done
        ),
        "errors": [
            {k: s.get(k) for k in ("original_key", "filename", "error", "stage")}
            for s in states + video_states
            if s.get("error") and s.get("stage") != "trashed"
        ],
    }


def savings_report(root):
    result = {
        "scope": "Confirmed replacements only; unchanged assets excluded",
        "images": {},
        "videos": {},
    }
    for name, folder, size_field in [
        ("images", "work-api", "avif_bytes"),
        ("videos", "work-video", "encoded_bytes"),
    ]:
        states = [
            json.loads(p.read_text()) for p in (root / folder).glob("*/state.json")
        ]
        done = [s for s in states if s.get("stage") == "trashed"]
        before = sum(s["original_bytes"] for s in done)
        after = sum(s[size_field] for s in done)
        result[name] = {
            "replaced": len(done),
            "permanently_deleted_originals": sum(
                bool(s.get("original_deleted_permanently")) for s in done
            ),
            "sources_in_recoverable_trash": sum(
                not s.get("original_deleted_permanently") for s in done
            ),
            "before_bytes": before,
            "after_bytes": after,
            "saved_bytes": before - after,
            "saved_percent": round(100 * (before - after) / before, 2) if before else 0,
        }
    return result


def validate_cdp_url(url):
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in (
        "127.0.0.1",
        "localhost",
        "::1",
    ):
        raise ValueError(
            "CDP URL must use http(s) on loopback (127.0.0.1, localhost, or ::1)"
        )
    return url


def copy_to_clipboard(text):
    import shutil

    candidates = (
        [["pbcopy"]]
        if sys.platform == "darwin"
        else [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    )
    for command in candidates:
        if not shutil.which(command[0]):
            continue
        try:
            subprocess.run(command, input=text, text=True, check=True)
            return command[0]
        except Exception:
            continue
    return None


def write_bootstrap(root, key):
    dest = root / "bootstrap.js"
    code = (CODE / "api-bridge.js").read_text().replace("__BRIDGE_KEY__", key)
    dest.write_text(code)
    dest.chmod(0o600)
    return dest, code


async def ensure_broker():
    # Local-only server; no Google cookies/tokens are exported to Python.
    config = CODE / ".bridge.json"
    import urllib.request

    active = False
    if config.exists():
        c = json.loads(config.read_text())
        try:
            with urllib.request.urlopen(
                c["url"] + "/bootstrap?key=" + c["key"], timeout=2
            ) as r:
                active = r.status == 200
        except Exception:
            pass
    broker = None
    if not active:
        broker = subprocess.Popen([sys.executable, str(CODE / "api-bridge.py")])
        for _ in range(50):
            if config.exists():
                c = json.loads(config.read_text())
                try:
                    with urllib.request.urlopen(
                        c["url"] + "/bootstrap?key=" + c["key"], timeout=0.2
                    ) as r:
                        if r.status == 200:
                            active = True
                            break
                except Exception:
                    pass
            await asyncio.sleep(0.1)
        if not active:
            broker.terminate()
            broker.wait(timeout=5)
            raise RuntimeError(
                "Local broker did not become ready. Check port 8765 and restart the connection."
            )
    return json.loads(config.read_text()), broker


def stop_broker(broker):
    if broker:
        broker.terminate()
        try:
            broker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            broker.kill()
            broker.wait()


async def attach_loop(page, script):
    script = script.replace(
        "(async()=>{", "window.avifBridgeWorker = (async()=>{", 1
    )
    while not page.is_closed():
        try:
            ready = await page.evaluate(
                "location.hostname === 'photos.google.com' && !!window.WIZ_global_data?.SNlM0e && !window.avifBridgeV3"
            )
            if ready:
                await page.evaluate("() => { " + script + "; return true; }")
                print(
                    "Bridge attached. Run plan/run/audit in another terminal; account-bound tasks stay scoped after navigation.",
                    flush=True,
                )
        except Exception as error:
            if page.is_closed():
                break
            # Navigation briefly destroys the page context. Reattach only
            # after the normal signed-in page becomes ready again.
            print(
                f"Waiting for the Photos tab: {type(error).__name__}",
                flush=True,
            )
        await asyncio.sleep(2)


async def connect(profile):
    from playwright.async_api import async_playwright

    c, broker = await ensure_broker()
    script = (CODE / "api-bridge.js").read_text().replace("__BRIDGE_KEY__", c["key"])
    try:
        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(
                str(profile.resolve()),
                channel="chrome",
                headless=False,
                ignore_default_args=["--enable-automation"],
            )
            try:
                page = await context.new_page()
                await page.goto("https://photos.google.com/")
                print(
                    "Sign in to the intended Google account. Allow the local-device connection when Chrome asks. Keep this terminal and tab open.",
                    flush=True,
                )
                await attach_loop(page, script)
            finally:
                await context.close()
    finally:
        stop_broker(broker)


async def connect_cdp(cdp_url):
    from playwright.async_api import async_playwright

    cdp_url = validate_cdp_url(cdp_url)
    c, broker = await ensure_broker()
    script = (CODE / "api-bridge.js").read_text().replace("__BRIDGE_KEY__", c["key"])
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(cdp_url)
            try:
                pages = [p for ctx in browser.contexts for p in ctx.pages]
                page = next(
                    (p for p in pages if "photos.google.com" in (p.url or "")), None
                )
                if page is None:
                    context = browser.contexts[0] if browser.contexts else await browser.new_context()
                    page = await context.new_page()
                    await page.goto("https://photos.google.com/")
                print(
                    f"Connected to existing Chrome over {cdp_url}. Keep this terminal and the Photos tab open.",
                    flush=True,
                )
                await attach_loop(page, script)
            finally:
                await browser.close()
    finally:
        stop_broker(broker)


async def connect_existing(root):
    from photos_api import API

    c, broker = await ensure_broker()
    dest, code = write_bootstrap(root, c["key"])
    tool = copy_to_clipboard(code)
    print(f"Bootstrap saved to {dest}.", flush=True)
    if tool:
        print(
            f"Copied to clipboard ({tool}). In your signed-in photos.google.com tab, open DevTools Console, paste, and press Enter.",
            flush=True,
        )
    else:
        print(
            f"Paste the contents of {dest} once into your signed-in photos.google.com DevTools Console.",
            flush=True,
        )
    print("Waiting for the signed-in Photos tab to connect...", flush=True)
    api = API()
    try:
        while True:
            try:
                info = await asyncio.to_thread(api.call, {"op": "hello"}, 5)
                print(
                    f"Connected as {info['account']} (authuser={info.get('authuser', 0)}). "
                    "Keep this terminal and the Photos tab open; run plan/run/videos/audit in another terminal.",
                    flush=True,
                )
                break
            except Exception:
                await asyncio.sleep(1)
        while True:
            await asyncio.sleep(60)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        stop_broker(broker)


def main():
    p = parser()
    args = p.parse_args()
    os.umask(0o077)
    root = args.data_dir.resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    selection = None
    if args.command in (
        "run",
        "migrate",
        "videos",
        "plan",
        "audit",
        "purge-originals",
        "verify-backups",
    ):
        try:
            selection = from_args(args)
        except ValueError as e:
            p.error(str(e))
        if args.command in ("migrate", "videos"):
            wanted = "images" if args.command == "migrate" else "videos"
            if selection.media not in ("all", wanted):
                p.error(f"{args.command} only processes {wanted}")
            selection.media = wanted
        if args.command == "videos" and args.repair and args.batch_size != 1:
            p.error("videos --repair requires --batch-size 1")
    os.environ["GOOGLE_PHOTOS_DATA_DIR"] = str(root)
    # One modifying workflow per account directory, including combined runs.
    lock = None
    if args.command in (
        "scan",
        "catalog",
        "audit",
        "plan",
        "run",
        "migrate",
        "videos",
        "purge-originals",
    ):
        import fcntl

        lock = (root / ".migration.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A migration is already running for this data directory")
    from photos_api import API
    from migration import Migration

    if args.command in ("run", "migrate", "videos", "plan"):
        invpath = root / "inventory-api.json"
        catpath = root / "catalog-api.json"
        inv = json.loads(invpath.read_text()) if invpath.exists() else scan(root, API())
        if not inv.get("complete"):
            raise SystemExit("Inventory incomplete; run scan again before proceeding")
        cat = json.loads(catpath.read_text()) if catpath.exists() else None
        if selection.media == "videos":
            from selection import is_video

            catalog_inventory = {**inv, "items": [row for row in inv["items"] if is_video(row)]}
        else:
            catalog_inventory = inv
        if not cat or any(r[0] not in cat["items"] for r in catalog_inventory["items"]):
            cat = catalog(root, API(), catalog_inventory)
        if cat["account"] != inv["account"]:
            raise SystemExit("Catalog account mismatch")
        if args.command == "plan" or args.dry_run or not args.apply:
            print(json.dumps(preview(root, selection, inv, cat), indent=2))
            if args.command != "plan":
                print(
                    "Preview only. Add --apply to convert. Permanent source removal additionally requires --confirm-permanent-delete; --delete-mode trash keeps recovery."
                )
            return
    if args.command == "broker":
        os.execv(sys.executable, [sys.executable, str(CODE / "api-bridge.py")])
    elif args.command == "self-test":
        raise SystemExit(
            subprocess.call(
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    str(CODE / "tests"),
                    "-v",
                ]
            )
        )
    elif args.command == "bootstrap":
        cfg = json.loads((CODE / ".bridge.json").read_text())
        dest, code = write_bootstrap(root, cfg["key"])
        copied = copy_to_clipboard(code) if args.copy else None
        extra = f" Also copied to clipboard ({copied})." if copied else ""
        print(
            f"Bootstrap saved to {dest}.{extra} Run its contents once in the signed-in Photos DevTools console."
        )
    elif args.command == "connect":
        if args.existing:
            asyncio.run(connect_existing(root))
        elif args.cdp_url:
            try:
                validate_cdp_url(args.cdp_url)
            except ValueError as e:
                p.error(str(e))
            asyncio.run(connect_cdp(args.cdp_url))
        else:
            asyncio.run(connect(args.profile or root / "chrome-profile"))
    elif args.command == "doctor":
        from diagnostics import doctor

        result = doctor(root)
        print(json.dumps(result, indent=2))
        if not result["ready"]:
            raise SystemExit(1)
    elif args.command == "convert":
        from converter import convert

        print(
            json.dumps(
                convert(args.source, args.output, args.quality, args.speed), indent=2
            )
        )
    elif args.command == "status":
        print(json.dumps(status(root), indent=2))
    elif args.command == "report":
        print(json.dumps(savings_report(root), indent=2))
    elif args.command == "verify-backups":
        from removal import verify_backups

        result = verify_backups(root, selection)
        print(json.dumps(result, indent=2))
        if not result["complete"]:
            raise SystemExit(2)
    elif args.command == "purge-originals":
        from removal import create_plan, execute, summary, downgrade_to_trash

        if args.apply and not args.dry_run and selection.delete_mode == "trash":
            downgrade_to_trash(root, selection)
        plan = create_plan(root, selection)
        print(json.dumps(summary(plan), indent=2))
        if not args.apply or args.dry_run or not plan["items"]:
            return
        if not args.confirm_permanent_delete:
            print(
                "Review permanent-delete-plan.json and add --confirm-permanent-delete to authorize irreversible removal"
            )
            raise SystemExit(2)
        execute(root, selection, confirmed=True)
        from audit_library import audit

        if not audit(root, selection=selection)["complete"]:
            raise SystemExit(2)
    elif args.command == "videos":
        from video_migration import Videos
        from removal import IncrementalRemoval

        cleanup = IncrementalRemoval(
            root, selection, confirmed=args.confirm_permanent_delete
        )

        if args.repair:
            from video_repair import VideoRepair

            worker = VideoRepair(selection=selection, after_batch=cleanup)
        else:
            worker = Videos(
                selection=selection,
                after_batch=cleanup,
                compact_av1=args.compact_av1,
                batch_size=args.batch_size,
            )
        errors, waiting = worker.run()
        if errors or waiting:
            raise SystemExit(2)
        complete_workflow(root, selection, args)
    elif args.command == "run":
        import concurrent.futures
        import threading
        from video_migration import Videos
        from removal import IncrementalRemoval
        from workflow import batches

        stop = threading.Event()
        cleanup = IncrementalRemoval(
            root, selection, confirmed=args.confirm_permanent_delete
        )
        images = Migration(
            args.quality,
            args.speed,
            args.threads,
            args.workers,
            selection=selection,
            batch_size=args.batch_size,
            after_batch=cleanup,
            stop_event=stop,
        )
        videos = Videos(selection=selection, after_batch=cleanup, stop_event=stop)
        rows = selection.select(images.inventory, images.catalog)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            for group in batches(rows, args.batch_size):
                image_job = pool.submit(images.run, rows=group)
                video_job = pool.submit(videos.run, rows=group)
                try:
                    outcomes = [image_job.result(), video_job.result()]
                except BaseException:
                    stop.set()
                    raise
                if any(errors or waiting for errors, waiting in outcomes):
                    stop.set()
                    raise SystemExit(2)
        complete_workflow(root, selection, args)
    elif args.command == "scan":
        if args.append:
            append_inventory(root, API())
            return
        if any(
            next((root / folder).glob("*/state.json"), None)
            for folder in ("work-api", "work-video")
        ):
            raise SystemExit(
                "Refusing to overwrite an active migration snapshot. Reuse it or use scan --append for new arrivals."
            )
        scan(root, API())
    elif args.command == "catalog":
        catalog(root, API(), json.loads((root / "inventory-api.json").read_text()))
    elif args.command == "migrate":
        from removal import IncrementalRemoval

        errors, waiting = Migration(
            args.quality,
            args.speed,
            args.threads,
            args.workers,
            selection=selection,
            batch_size=args.batch_size,
            after_batch=IncrementalRemoval(
                root, selection, confirmed=args.confirm_permanent_delete
            ),
        ).run()
        print(json.dumps(status(root), indent=2))
        if errors or waiting:
            raise SystemExit(2)
        complete_workflow(root, selection, args)
    elif args.command == "audit":
        from audit_library import audit

        if not audit(root, selection=selection, verify_exports=args.verify_exports)[
            "complete"
        ]:
            raise SystemExit(2)


if __name__ == "__main__":
    main()
