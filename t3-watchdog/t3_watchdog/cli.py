"""Command-line interface for t3-watchdog."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from t3_watchdog import collect, config, context, engine


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config", dest="config_path", default=None, help="Config JSON path"
    )
    parser.add_argument(
        "--data-dir", dest="data_dir", default=None, help="Runtime data directory"
    )


def _add_runtime_flags(parser: argparse.ArgumentParser) -> None:
    _add_common_flags(parser)
    parser.add_argument(
        "--dry-run", action="store_true", help="Make no writes or calls"
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument(
        "--require-t3",
        action="store_true",
        help="Fail outside T3 Code execution context",
    )


def _check_context_gate(cfg: dict[str, Any], require_flag: bool) -> bool:
    if (require_flag or cfg.get("require_t3_context")) and not context.in_t3_context():
        print("error: t3-watchdog requires an active T3 Code context", file=sys.stderr)
        return False
    return True


def _load_runtime(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], dict[str, Path], list[str], bool]:
    cfg, cfg_path, warnings, exists = config.load_config(args.config_path)
    paths = config.resolve_paths(
        config_path=cfg_path if args.config_path is not None else None,
        data_dir_override=getattr(args, "data_dir", None),
        t3_home_override=cfg.get("t3_home"),
    )
    return cfg, paths, warnings, exists


def _cmd_detect(args: argparse.Namespace) -> int:
    matched = context.active_vars()
    info = {"in_t3_context": bool(matched), "matched_vars": matched}
    if args.json:
        print(json.dumps(info))
    elif matched:
        print(f"t3_context: active ({', '.join(matched)})")
    else:
        print("t3_context: inactive")
    return 0 if matched else 1


def _cmd_init(args: argparse.Namespace) -> int:
    cfg_file, runtime_dir, created = config.init_config(
        config_path=args.config_path,
        data_dir_override=args.data_dir,
        force=args.force,
    )
    state = "created" if created else "kept existing"
    print(f"config: {cfg_file} ({state})")
    print(f"data: {runtime_dir}")
    return 0


def _cmd_paths(args: argparse.Namespace) -> int:
    t3_home_override: str | None = None
    log_override: str | None = None
    target_cfg = (
        Path(args.config_path).expanduser().resolve()
        if args.config_path is not None
        else config.resolve_paths()["config"]
    )
    if target_cfg.is_file():
        try:
            cfg, _, _, _ = config.load_config(args.config_path)
            t3_home_override = cfg.get("t3_home")
            log_override = (cfg.get("logging") or {}).get("path")
        except config.ConfigError as exc:
            print(f"warning: {exc}", file=sys.stderr)
    paths = config.resolve_paths(
        config_path=args.config_path,
        data_dir_override=args.data_dir,
        t3_home_override=t3_home_override,
        logging_path_override=log_override,
    )
    print(f"config: {paths['config']}")
    print(f"data: {paths['data_dir']}")
    print(f"state: {paths['state']}")
    print(f"lock: {paths['lock']}")
    print(f"logs: {paths['logs']}")
    print(f"t3_home: {paths['t3_home']}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg, paths, _warnings, exists = _load_runtime(args)
    if not _check_context_gate(cfg, args.require_t3):
        return 1
    in_t3 = context.in_t3_context()
    db_path = paths["t3_home"] / "userdata" / "statev2.sqlite"
    t3_bin = collect.find_t3_binary(cfg.get("t3_bin"))
    overrides = config.diff_from_defaults(cfg)
    print(f"config: {paths['config']} ({'present' if exists else 'defaults'})")
    print(f"data: {paths['data_dir']}")
    print(f"t3_context: {'active' if in_t3 else 'inactive'}")
    print(f"t3_db: {db_path} ({'present' if db_path.is_file() else 'missing'})")
    print(f"t3_cli: {t3_bin or 'not found'}")
    print(f"peers: {len(cfg.get('peers') or [])}")
    print(f"overrides: {', '.join(overrides) if overrides else 'none'}")
    print(f"allow_hard_interrupt: {str(bool(cfg['allow_hard_interrupt'])).lower()}")
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg, paths, _warnings, _exists = _load_runtime(args)
    if not _check_context_gate(cfg, args.require_t3):
        return 1
    out = engine.run_scan(cfg=cfg, data_dir=paths["data_dir"], dry_run=args.dry_run)
    if args.json:
        print(json.dumps(out))
    else:
        print(out["summary"])
    return 0


def _cmd_dispatch(args: argparse.Namespace) -> int:
    cfg, paths, _warnings, _exists = _load_runtime(args)
    if not _check_context_gate(cfg, args.require_t3):
        return 1
    if args.input_path:
        raw_text = Path(args.input_path).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        raw_text = sys.stdin.read()
    else:
        print(
            "error: dispatch expects scan JSON on stdin or --input PATH",
            file=sys.stderr,
        )
        return 2
    try:
        scan_out = json.loads(raw_text)
    except ValueError as exc:
        print(f"error: invalid scan JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(scan_out, dict):
        print("error: scan JSON must be an object", file=sys.stderr)
        return 2
    out = engine.run_dispatch(
        scan_out, cfg=cfg, data_dir=paths["data_dir"], dry_run=args.dry_run
    )
    if args.json:
        print(json.dumps(out))
    else:
        print(out["summary"])
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    cfg, paths, _warnings, _exists = _load_runtime(args)
    if not _check_context_gate(cfg, args.require_t3):
        return 1
    scan_out = engine.run_scan(
        cfg=cfg, data_dir=paths["data_dir"], dry_run=args.dry_run
    )
    dispatch_out = engine.run_dispatch(
        scan_out, cfg=cfg, data_dir=paths["data_dir"], dry_run=args.dry_run
    )
    if args.json:
        print(json.dumps({"scan": scan_out, "dispatch": dispatch_out}))
    else:
        print(scan_out["summary"])
        print(dispatch_out["summary"])
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    _cfg, paths, _warnings, _exists = _load_runtime(args)
    sys.stdout.write(engine.format_report(paths["data_dir"], as_json=args.json))
    return 0


def _cmd_watchdog(args: argparse.Namespace) -> int:
    cfg, paths, _warnings, _exists = _load_runtime(args)
    marker = None
    if args.notify:
        runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        digest = hashlib.sha256(
            str(paths["data_dir"].resolve()).encode("utf-8")
        ).hexdigest()[:12]
        marker = Path(runtime) / f"t3-watchdog-warning-{digest}"
    healthy, message = engine.check_watchdog(
        paths["data_dir"],
        grace_minutes=args.grace_minutes,
        marker=marker,
        cfg=cfg,
    )
    if not healthy:
        print(message, file=sys.stderr)
        return 1
    print(message)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="t3-watchdog",
        description="T3 Code-only zero-LLM tripwire monitor and lazy per-project Driver dispatcher.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_detect = sub.add_parser("detect", help="Check whether T3 Code context is active")
    p_detect.add_argument("--json", action="store_true", help="Emit JSON output")
    p_detect.set_defaults(func=_cmd_detect)

    p_init = sub.add_parser("init", help="Create config.json from built-in defaults")
    _add_common_flags(p_init)
    p_init.add_argument(
        "--force", action="store_true", help="Overwrite existing config"
    )
    p_init.set_defaults(func=_cmd_init)

    p_paths = sub.add_parser("paths", help="Print resolved config, data, and T3 paths")
    _add_common_flags(p_paths)
    p_paths.set_defaults(func=_cmd_paths)

    p_doctor = sub.add_parser(
        "doctor", help="Check prerequisites and effective overrides"
    )
    _add_common_flags(p_doctor)
    p_doctor.add_argument(
        "--require-t3", action="store_true", help="Fail outside T3 Code"
    )
    p_doctor.set_defaults(func=_cmd_doctor)

    p_scan = sub.add_parser("scan", help="Evaluate tripwires across configured hosts")
    _add_runtime_flags(p_scan)
    p_scan.set_defaults(func=_cmd_scan)

    p_dispatch = sub.add_parser(
        "dispatch", help="Dispatch Drivers and notices from scan JSON"
    )
    _add_runtime_flags(p_dispatch)
    p_dispatch.add_argument(
        "--input", dest="input_path", default=None, help="Scan JSON file"
    )
    p_dispatch.set_defaults(func=_cmd_dispatch)

    p_run = sub.add_parser("run", help="Run scan followed by dispatch")
    _add_runtime_flags(p_run)
    p_run.set_defaults(func=_cmd_run)

    p_report = sub.add_parser(
        "report", help="Print the latest sweep checkpoint summary"
    )
    _add_common_flags(p_report)
    p_report.add_argument("--json", action="store_true", help="Emit JSON output")
    p_report.set_defaults(func=_cmd_report)

    p_watch = sub.add_parser(
        "watchdog", help="Verify the latest live sweep checkpoint is fresh"
    )
    _add_common_flags(p_watch)
    p_watch.add_argument(
        "--notify", action="store_true", help="Notify via notifier_command once"
    )
    p_watch.add_argument(
        "--grace-minutes", type=int, default=None, help="Override grace window"
    )
    p_watch.set_defaults(func=_cmd_watchdog)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except config.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
