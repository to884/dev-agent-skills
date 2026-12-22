#!/usr/bin/env python3
"""ask-codex: Claude Code から Codex CLI の GPT-6.3 Astra または GPT-6.2 Sol に 1 つのタスクを依頼する。

Codex の最終メッセージだけを標準出力（と --out のファイル）に返す。進行のログは標準エラーに出す。
長い依頼は --detach で切り離して起動し、wait で受け取る。
review は、指定した対象の欠陥や反例を探す敵対的レビューを、読み取り専用で頼む。

使い方:
  python ask_codex.py check
  python ask_codex.py ask (--task <text> | --task-file <path>) [--model astra|sol] [--effort medium|high|xhigh]
                      [--mode analysis|edit] [--out <file>] [--detach] [--resume <session-id>]
                      [--cwd <dir>] [--timeout 1800]
  python ask_codex.py review [--target <path> ...] [--diff [REV]] [--task <text> | --task-file <path>]
                      [--model astra|sol] [--effort medium|high|xhigh] [--out <file>] [--detach]
                      [--resume <session-id>] [--cwd <dir>] [--timeout 1800]
  python ask_codex.py wait <out> [--timeout 570]
  python ask_codex.py status <out>
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

NAME = "ask-codex"
SKILL_DIR = Path(__file__).resolve().parent.parent
TEMPLATE = SKILL_DIR / "templates" / "task.md"
TEMPLATE_REVIEW = SKILL_DIR / "templates" / "adversarial.md"
DIFF_INLINE_LIMIT = 200_000  # 差分をプロンプトへ埋め込む上限（バイト）。超えたらファイルを読ませる。
NO_INTENT = "（指定なし。対象から読み取れる目的を仮定し、仮定であることを書く）"

MODELS = {"astra": ("gpt-6.3-astra", "GPT-6.3 Astra"), "sol": ("gpt-6.2-sol", "GPT-6.2 Sol")}
DEFAULT_MODEL = "astra"
EFFORTS = ("medium", "high", "xhigh")
DEFAULT_EFFORT = "high"
SANDBOX = {"analysis": "read-only", "edit": "workspace-write"}


# ---------------------------------------------------------------------------
# 共通
# ---------------------------------------------------------------------------

def log(msg: str) -> None:
    print(f"[{NAME} {dt.datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def write_text(p: Path, s: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(s, encoding="utf-8", newline="\n")


def child_env() -> dict:
    """子プロセスの環境。Claude Code のセッション内から呼ばれたときに引き継がれる `CLAUDE*` を外す。"""
    env = dict(os.environ)
    keep = {"CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CONFIG_DIR"}
    for k in list(env):
        if k.startswith("CLAUDE") and k not in keep:
            env.pop(k)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def find_codex() -> str:
    p = os.environ.get("ASK_CODEX_EXE") or shutil.which("codex")
    if p:
        return p
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
    cands = sorted(base.glob("*/codex.exe"), key=lambda x: x.stat().st_mtime)
    if cands:
        return str(cands[-1])
    raise SystemExit("codex CLI が見つかりません。環境変数 ASK_CODEX_EXE で実行ファイルを指定してください。")


def resolve_model(name: str) -> tuple[str, str]:
    value = name.strip()
    key = value.lower()
    if key in MODELS:
        return MODELS[key]
    if "-" in value:  # モデル ID をそのまま渡した
        return value, value
    raise SystemExit(f"未知のモデル: {name}（{'、'.join(MODELS)} かモデル ID を指定する）")


# ---------------------------------------------------------------------------
# CLI の確認
# ---------------------------------------------------------------------------

def _quiet_run(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=child_env(), timeout=timeout)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def parse_codex_auth(returncode: int | None, output: str) -> tuple[bool, str]:
    """`codex login status` はログイン済みなら終了コード 0 で `Logged in using ChatGPT` のような 1 行を出す。"""
    line = next((ln.strip() for ln in output.splitlines() if "logged in" in ln.lower()), "")
    if returncode == 0 and line and not line.lower().startswith("not "):
        return True, line
    return False, (line or _first_line(output) or "未ログイン") + "。`codex login` を実行してください"


API_HOSTS = ("chatgpt.com", "api.openai.com")  # ChatGPT ログインと API キーのどちらか
NET_HINT = "サンドボックスや proxy の設定を確かめる"


def _proxy_target(env: dict | None = None) -> tuple[str, int] | None:
    """HTTPS_PROXY が設定されていれば、その host と port を返す。"""
    env = os.environ if env is None else env
    url = env.get("HTTPS_PROXY") or env.get("https_proxy") or ""
    if not url:
        return None
    rest = url.split("://", 1)[-1].rstrip("/").rsplit("@", 1)[-1]
    host, _, port = rest.partition(":")
    return host, (int(port) if port.isdigit() else 443)


def network_ok(hosts: tuple[str, ...] = API_HOSTS) -> tuple[bool, str]:
    """API のホスト（プロキシがあればプロキシ）へ TCP 接続できるかを 5 秒で確かめる。
    ネットワークが遮断された環境で CLI が長く待ってから落ちるのを、先に見つけて止める。"""
    proxy = _proxy_target()
    targets = [proxy] if proxy else [(h, 443) for h in hosts]
    errors = []
    for host, port in targets:
        try:
            with socket.create_connection((host, port), timeout=5):
                return True, f"到達できる（{host}:{port}）"
        except OSError as e:
            errors.append(f"{host}:{port} {e}")
    return False, "到達できない（" + "; ".join(errors) + "）。" + NET_HINT


def check_codex() -> dict:
    info = {"exe": "", "version": "", "auth": "", "net": "", "ok": False}
    try:
        exe = find_codex()
    except SystemExit as e:
        info["auth"] = str(e)
        return info
    info["exe"] = exe
    try:
        info["version"] = _first_line(_quiet_run([exe, "--version"]).stdout) or "?"
        proc = _quiet_run([exe, "login", "status"])
        auth_ok, info["auth"] = parse_codex_auth(proc.returncode, proc.stdout + proc.stderr)
    except (OSError, subprocess.TimeoutExpired) as e:
        auth_ok, info["auth"] = False, f"実行できません（{e}）"
    net_ok, info["net"] = network_ok()
    info["ok"] = auth_ok and net_ok
    return info


def preflight() -> str:
    info = check_codex()
    if not info["ok"]:
        raise SystemExit(f"codex: {info['auth']} / ネットワーク: {info['net'] or '未確認'}")
    return info["exe"]


def cmd_check(args: argparse.Namespace) -> None:
    r = check_codex()
    print("| CLI | 実行ファイル | バージョン | 認証 | ネットワーク |")
    print("| --- | --- | --- | --- | --- |")
    print(f"| codex | {r['exe'] or '見つかりません'} | {r['version'] or '-'} | {r['auth']} | {r['net'] or '-'} |")
    if not r["ok"]:
        raise SystemExit("codex CLI が使えません。上の表の項目を直してからやり直してください。")
    print("codex CLI が使えます。")


# ---------------------------------------------------------------------------
# CLI 呼び出し
# ---------------------------------------------------------------------------

class CallResult:
    def __init__(self) -> None:
        self.ok = False
        self.text = ""
        self.session_id: str | None = None
        self.error = ""
        self.stdout = ""
        self.stderr = ""
        self.usage: dict = {}
        self.returncode: int | None = None


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        subprocess.run(["kill", "-9", str(pid)], capture_output=True)


def _reap_children(pid: int) -> None:
    """Windows の Codex は `codex-windows-sandbox-setup.exe` が本体の終了後もパイプを握って残ることがある。"""
    if os.name != "nt":
        return
    query = (
        f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={pid}' | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", query], capture_output=True)


def _run(cmd: list[str], prompt: str, cwd: Path, timeout: int) -> tuple[int | None, str, str]:
    """CLI を起動し、プロンプトを標準入力で渡し、標準出力と標準エラーを集めて返す。"""
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", cwd=str(cwd), env=child_env(),
    )
    out_lines: list[str] = []
    err_lines: list[str] = []

    def pump(stream, sink: list[str]) -> None:
        for line in iter(stream.readline, ""):
            sink.append(line)

    readers = [
        threading.Thread(target=pump, args=(proc.stdout, out_lines), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, err_lines), daemon=True),
    ]
    for t in readers:
        t.start()
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    timed_out = False
    try:
        rc: int | None = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc.pid)
        rc = None
    _reap_children(proc.pid)
    for t in readers:
        t.join(timeout=10)
    err = "".join(err_lines)
    if timed_out:
        err += f"\n[{NAME}] timeout after {timeout}s\n"
    return rc, "".join(out_lines), err


def call_codex(exe: str, model: str, effort: str, prompt: str, cwd: Path, timeout: int,
               sandbox: str, resume: str | None = None, sandbox_on_resume: bool = False) -> CallResult:
    r = CallResult()
    common = ["-c", f'model_reasoning_effort="{effort}"', "-c", 'approval_policy="never"', "--json"]
    if os.name == "nt":
        common += ["-c", "features.prefer_mxc=true"]
    if resume:
        # exec resume は -s / -C を持たず、元のセッションの設定を引き継ぐ。review は編集用セッションの
        # 続きでも書き込めないように、サンドボックスを設定の上書き（-c）で明示する。
        if sandbox_on_resume:
            common += ["-c", f'sandbox_mode="{sandbox}"']
        cmd = [exe, "exec", "resume", *common, "-m", model, resume, "-"]
    else:
        cmd = [exe, "exec", *common, "-m", model, "-s", sandbox, "-C", str(cwd), "-"]
    r.returncode, r.stdout, r.stderr = _run(cmd, prompt, cwd, timeout)
    if r.returncode is None:
        r.error = "timeout"
        return r
    # 最終回答は「最後のツール実行より後に出た agent_message」の連なり。長い回答が複数の
    # メッセージに分かれても拾う。agent_message と reasoning 以外の項目が来たら捨てる。
    msgs: list[str] = []
    last_msg = ""
    errors: list[str] = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = ev.get("type")
        if t == "thread.started":
            r.session_id = ev.get("thread_id")
        elif t == "item.completed":
            item = ev.get("item") or {}
            itype = item.get("type")
            if itype == "agent_message":
                text = item.get("text") or ""
                if text:
                    msgs.append(text)
                    last_msg = text
            elif itype == "error":
                errors.append(item.get("message") or "")
                msgs.clear()
            elif itype != "reasoning":
                msgs.clear()
        elif t == "turn.completed":
            r.usage = ev.get("usage") or {}
        elif t == "turn.failed":
            errors.append(json.dumps(ev.get("error"), ensure_ascii=False))
    joined = "".join(msgs).strip()
    r.text = joined if joined else last_msg
    if not last_msg.strip():
        r.error = "codex の最終メッセージが空です: " + (" / ".join(errors) or _first_line(r.stderr))[:300]
        return r
    r.ok = True
    return r


# ---------------------------------------------------------------------------
# プロンプトと状態ファイル
# ---------------------------------------------------------------------------

def mode_note(mode: str) -> str:
    if mode == "edit":
        return (
            "- 作業ツリーを直接編集してよい。コミットはしない。\n"
            "- ビルドやテストができれば実行し、結果の要点を書く。変更したファイルの一覧を最終メッセージに含める。"
        )
    return "- 調査と判断の依頼である。リポジトリのファイルを書き換えない。読むための道具は使える。"


def build_prompt(task: str, mode: str, template: Path = TEMPLATE, **extra: str) -> str:
    tpl = string.Template(read_text(template))
    return tpl.safe_substitute(TASK=task.strip(), MODE_NOTE=mode_note(mode), **extra)


def status_path(out: Path) -> Path:
    return Path(str(out) + ".status.json")


def write_status(target: Path, **fields) -> None:
    write_text(status_path(target), json.dumps(fields, ensure_ascii=False, indent=2) + "\n")


def read_status(out: Path) -> dict | None:
    p = status_path(out)
    if not p.exists():
        return None
    return json.loads(read_text(p))


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        proc = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in proc.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 敵対的レビューの対象
# ---------------------------------------------------------------------------

def capture_diff(rev: str, cwd: Path) -> str:
    """`git diff <rev>` を取り込む。作業ツリーが後で変わっても、同じ差分をレビューさせるため。"""
    proc = subprocess.run(["git", "diff", rev], cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"git diff {rev} に失敗しました: {_first_line(proc.stderr)}")
    return proc.stdout


def _fence(text: str) -> str:
    """本文に含まれるどのバッククォートの連なりより長いフェンス。Markdown の差分で囲みが壊れないように。"""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def build_target(targets: list[str], diff_text: str | None, diff_label: str, diff_path: Path | None) -> str:
    """プロンプトの「レビューの対象」節。ファイルはパスだけを書いて読ませ、差分は埋め込む。"""
    parts = []
    if targets:
        parts.append("次のファイルとディレクトリを、自分で読んでレビューする。\n\n"
                     + "\n".join(f"- `{t}`" for t in targets))
    if diff_text is not None:
        if len(diff_text.encode("utf-8")) <= DIFF_INLINE_LIMIT:
            fence = _fence(diff_text)
            parts.append(f"次の差分（`{diff_label}`）をレビューする。\n\n{fence}diff\n{diff_text.rstrip()}\n{fence}")
        else:
            parts.append(f"差分（`{diff_label}`）が大きいので、`{diff_path}` を直接読んでレビューする。")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# サブコマンド
# ---------------------------------------------------------------------------

def _read_task(args: argparse.Namespace, required: bool = True) -> str:
    if args.task_file:
        return read_text(Path(args.task_file))
    if args.task:
        return args.task
    if required:
        raise SystemExit("--task か --task-file のどちらかを指定してください。")
    return ""


def default_out() -> Path:
    return Path(tempfile.gettempdir()) / NAME / f"{dt.datetime.now():%Y%m%d-%H%M%S}.md"


def _call_child_args(args: argparse.Namespace, model_id: str, out: Path, cwd: Path) -> list[str]:
    """切り離した子プロセスへ渡す、ask と review に共通の引数。"""
    child = ["--model", model_id, "--effort", args.effort, "--out", str(out), "--cwd", str(cwd),
             "--timeout", str(args.timeout)]
    if args.resume:
        child += ["--resume", args.resume]
    return child


def _spawn_detached(subcmd: str, child_args: list[str], out: Path, cwd: Path, meta: dict, started: str) -> None:
    child = [sys.executable, str(Path(__file__).resolve()), subcmd, *child_args]
    out.parent.mkdir(parents=True, exist_ok=True)  # 既定の一時ディレクトリや --out の親が無くても起動できるように
    logf = open(str(out) + ".log", "w", encoding="utf-8")
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(child, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                            cwd=str(cwd), env=child_env(), close_fds=True, **kwargs)
    logf.close()  # 子は自分の複製を持つ。親が握ったままだとファイルを消せない
    write_status(out, state="running", pid=proc.pid, started=started, out=str(out), **meta)
    script = Path(__file__).resolve()
    print(f"[{NAME}] 切り離して起動しました。pid {proc.pid}、{meta['label']}、effort {meta['effort']}、{meta['mode']}")
    print(f"[{NAME}] 結果: {out}")
    print(f"[{NAME}] 受け取る: python \"{script}\" wait \"{out}\"")


def _execute(args: argparse.Namespace, prompt: str, mode: str, out: Path | None, cwd: Path,
             meta: dict, started: str) -> None:
    """Codex を呼び、最終メッセージを標準出力（と out）に書く。ask と review が共有する。"""
    exe = preflight()
    if out is not None:
        write_status(out, state="running", pid=os.getpid(), started=started, out=str(out), **meta)
    what = "敵対的レビューを依頼" if meta["kind"] == "review" else "依頼"
    log(f"{meta['label']} に{what}（effort {meta['effort']}、{mode}、cwd {cwd}）")
    res = call_codex(exe, meta["model"], meta["effort"], prompt, cwd, args.timeout, SANDBOX[mode], args.resume,
                     sandbox_on_resume=meta["kind"] == "review")
    finished = dt.datetime.now().isoformat(timespec="seconds")
    if out is not None:
        if res.ok:
            write_text(out, res.text.rstrip() + "\n")
        else:
            write_text(Path(str(out) + ".error.log"), res.stdout + "\n--- stderr ---\n" + res.stderr)
        write_status(out, state="done" if res.ok else "failed", pid=os.getpid(), started=started,
                     finished=finished, out=str(out), session_id=res.session_id, usage=res.usage,
                     error=res.error, **meta)
    if not res.ok:
        log(f"失敗: {res.error}")
        if out is None:
            sys.stderr.write(res.stderr[-2000:])
        raise SystemExit(1)
    sys.stdout.write(res.text.rstrip() + "\n")
    sys.stdout.flush()
    log(f"完了。session {res.session_id}  usage {json.dumps(res.usage, ensure_ascii=False)}")


def cmd_ask(args: argparse.Namespace) -> None:
    model_id, label = resolve_model(args.model)
    task = _read_task(args)
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    out = Path(args.out).resolve() if args.out else None
    started = dt.datetime.now().isoformat(timespec="seconds")
    meta = {"kind": "ask", "model": model_id, "label": label, "effort": args.effort, "mode": args.mode,
            "cwd": str(cwd)}

    if args.detach:
        out = out or default_out()
        task_path = Path(str(out) + ".task.md")
        write_text(task_path, task)
        child = ["--task-file", str(task_path), "--mode", args.mode, *_call_child_args(args, model_id, out, cwd)]
        _spawn_detached("ask", child, out, cwd, meta, started)
        return

    _execute(args, build_prompt(task, args.mode), args.mode, out, cwd, meta, started)


def cmd_review(args: argparse.Namespace) -> None:
    targets = args.target or []
    if not targets and args.diff is None and not args.diff_file:
        raise SystemExit("--target か --diff の少なくとも一方を指定してください。")
    model_id, label = resolve_model(args.model)
    task = _read_task(args, required=False)
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    out = Path(args.out).resolve() if args.out else None
    started = dt.datetime.now().isoformat(timespec="seconds")
    missing = [t for t in targets if not (cwd / t).exists()]
    if missing:
        raise SystemExit(f"レビュー対象が見つかりません: {'、'.join(missing)}（--cwd からの相対パスか絶対パスで指定する）")
    if args.detach and out is None:
        out = default_out()

    diff_text: str | None = None
    diff_path: Path | None = None
    diff_label = args.diff_label
    if args.diff_file:
        diff_path = Path(args.diff_file).resolve()
        diff_text = read_text(diff_path)
    elif args.diff is not None:
        diff_label = f"git diff {args.diff}"
        diff_text = capture_diff(args.diff, cwd)
        if not diff_text.strip():
            raise SystemExit(f"差分が空です（{diff_label}）。未追跡のファイルは含まれないので、--target で指定する。")
        diff_path = Path(str(out or default_out()) + ".target.diff")
        write_text(diff_path, diff_text)
        log(f"取り込んだ差分を {diff_path} に書きました")

    meta = {"kind": "review", "model": model_id, "label": label, "effort": args.effort, "mode": "analysis",
            "cwd": str(cwd), "targets": targets, "diff": diff_label or None}

    if args.detach:
        child: list[str] = []
        for t in targets:
            child += ["--target", t]
        if task:
            task_path = Path(str(out) + ".task.md")
            write_text(task_path, task)
            child += ["--task-file", str(task_path)]
        if diff_path is not None:
            child += ["--diff-file", str(diff_path), "--diff-label", diff_label]
        child += _call_child_args(args, model_id, out, cwd)
        _spawn_detached("review", child, out, cwd, meta, started)
        return

    target = build_target(targets, diff_text, diff_label, diff_path)
    prompt = build_prompt(task or NO_INTENT, "analysis", TEMPLATE_REVIEW, TARGET=target)
    _execute(args, prompt, "analysis", out, cwd, meta, started)


def cmd_wait(args: argparse.Namespace) -> None:
    out = Path(args.out).resolve()
    deadline = time.time() + args.timeout
    while True:
        st = read_status(out)
        if st is None:
            raise SystemExit(f"状態ファイルがありません: {status_path(out)}")
        if st["state"] != "running":
            break
        pid = st.get("pid")
        if pid and not _pid_alive(int(pid)):
            raise SystemExit(f"実行プロセス（pid {pid}）が結果を書かずに終わりました。{out}.log を見てください。")
        if time.time() >= deadline:
            print(f"[{NAME}] まだ実行中です（pid {pid}、開始 {st.get('started')}）。もう一度 wait を実行してください。",
                  file=sys.stderr)
            raise SystemExit(3)
        time.sleep(5)
    if st["state"] == "done":
        sys.stdout.write(read_text(out))
        sys.stdout.flush()
        log(f"完了。session {st.get('session_id')}  usage {json.dumps(st.get('usage'), ensure_ascii=False)}")
        return
    raise SystemExit(f"失敗しました: {st.get('error')}。詳細は {out}.log と {out}.error.log を見てください。")


def cmd_status(args: argparse.Namespace) -> None:
    st = read_status(Path(args.out).resolve())
    if st is None:
        raise SystemExit("状態ファイルがありません。")
    print(json.dumps(st, ensure_ascii=False, indent=2))


def _add_call_args(p: argparse.ArgumentParser) -> None:
    """ask と review に共通の引数。"""
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"{'、'.join(MODELS)} かモデル ID（既定 {DEFAULT_MODEL}）")
    p.add_argument("--effort", choices=EFFORTS, default=DEFAULT_EFFORT, help=f"既定 {DEFAULT_EFFORT}")
    p.add_argument("--out", help="最終メッセージを書くファイル")
    p.add_argument("--detach", action="store_true", help="切り離して起動し、wait で受け取る")
    p.add_argument("--resume", help="続きを聞くセッション ID")
    p.add_argument("--cwd", help="Codex の作業ディレクトリ（既定は現在のディレクトリ）")
    p.add_argument("--timeout", type=int, default=1800, help="呼び出しの上限秒数（既定 1800）")


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check", help="codex の実行ファイル、バージョン、ログイン状態を確かめる")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("ask", help="Codex に依頼し、最終メッセージを受け取る")
    p.add_argument("--task", help="依頼の本文")
    p.add_argument("--task-file", help="依頼の本文を書いたファイル")
    p.add_argument("--mode", choices=list(SANDBOX), default="analysis", help="analysis は読み取り専用、edit は作業ツリーを編集できる")
    _add_call_args(p)
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("review", help="対象の欠陥や反例を探す敵対的レビューを依頼する（読み取り専用）")
    p.add_argument("--target", action="append", help="レビュー対象のファイルまたはディレクトリ。繰り返し指定できる")
    p.add_argument("--diff", nargs="?", const="HEAD", metavar="REV",
                   help="git diff REV を取り込んでレビューする（REV を省くと HEAD。未追跡のファイルは含まない）")
    p.add_argument("--task", help="対象が果たすべき目的（任意）")
    p.add_argument("--task-file", help="対象が果たすべき目的を書いたファイル（任意）")
    _add_call_args(p)
    p.add_argument("--diff-file", help=argparse.SUPPRESS)  # 切り離した子が、親の取り込んだ差分を読む
    p.add_argument("--diff-label", default="", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("wait", help="切り離した依頼の完了を待ち、最終メッセージを出す")
    p.add_argument("out")
    p.add_argument("--timeout", type=int, default=570, help="待つ上限秒数（既定 570）。超えたら終了コード 3")
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser("status", help="切り離した依頼の状態を出す")
    p.add_argument("out")
    p.set_defaults(func=cmd_status)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
