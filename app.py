from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
REPO_NAME = "GitHub-Art-Activity"
HOST = "127.0.0.1"
PORT = 8765
PRESETS_PATH = ROOT / "presets.json"
GENERATED_FILES = {"activity-log.txt", "commit-counter.txt"}
MAX_COMMITS = 40_000
publish_lock = threading.Lock()


def load_env():
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env()


class AppError(Exception):
    pass


def git_env():
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE"):
        env.pop(key, None)
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    return env


def run_git(args, cwd=None, check=True, timeout=30):
    if not shutil.which("git"):
        raise AppError("Git не найден. Установи Git for Windows.")
    try:
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, *args],
            cwd=str(cwd or ROOT), env=git_env(), stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", capture_output=True,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise AppError("Git не ответил вовремя. Повтори попытку после проверки подключения.") from exc
    if check and result.returncode:
        raise AppError(f"Git не выполнил {args[0]}. Проверь доступ к рабочему репозиторию и Git Credential Manager.")
    return result


def github_request(method, path, payload=None):
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise AppError("Не найден GITHUB_TOKEN. Добавь токен в файл .env в папке проекта и перезапусти приложение.")
    url = "https://api.github.com" + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "GitHub-Art-Activity-local-app",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw).get("message", raw)
        except Exception:
            detail = raw
        if e.code == 401:
            raise AppError("GitHub отклонил токен. Проверь .env: токен должен быть актуальным и без пробелов.")
        if e.code == 403:
            raise AppError(f"GitHub запретил действие (403): {detail}. Проверь права токена и лимиты API.")
        if e.code == 404:
            return 404, {}
        raise AppError(f"GitHub API вернул HTTP {e.code}: {detail}")
    except urllib.error.URLError as e:
        raise AppError(f"Не удалось подключиться к GitHub API: {e.reason}")


def github_user():
    _, user = github_request("GET", "/user")
    if not user.get("login"):
        raise AppError("GitHub API не вернул имя аккаунта.")
    return user


def repo_api_path(login):
    return f"/repos/{login}/{REPO_NAME}"


def repo_url(login):
    return f"https://github.com/{login}/{REPO_NAME}.git"


def require_art_repo(repo, user):
    login = user["login"]
    owner = repo.get("owner") or {}
    if (repo.get("full_name", "").casefold() != f"{login}/{REPO_NAME}".casefold()
            or owner.get("id") != user.get("id") or not user.get("id")
            or repo.get("private") is not True or repo.get("fork") is not False
            or repo.get("archived") or repo.get("disabled")):
        raise AppError("Перезапись разрешена только в собственном приватном репозитории рисунка.")
    permissions = repo.get("permissions") or {}
    if permissions.get("push") is not True:
        raise AppError("Нет права записи в рабочий репозиторий.")


def create_art_repo(user):
    status, repo = github_request("POST", "/user/repos", {
        "name": REPO_NAME,
        "description": "Generated contribution-calendar artwork",
        "private": True,
        "auto_init": False,
    })
    if status != 201:
        raise AppError("GitHub не подтвердил создание нового репозитория рисунка.")
    require_art_repo(repo, user)
    return repo


def inspect_art_history(work, url, branch):
    ref = f"refs/heads/{branch}"
    if run_git(["check-ref-format", ref], work, check=False).returncode:
        raise AppError("Не удалось подтвердить ветку рисунка.")
    lines = run_git(["ls-remote", "--refs", "--", url], work).stdout.splitlines()
    if not lines:
        return ""
    if len(lines) != 1:
        raise AppError("В репозитории есть дополнительные ветки или теги. Перезапись отменена.")
    before, _, remote_ref = lines[0].partition("\t")
    if remote_ref != ref or not re.fullmatch(r"[a-f0-9]{40}", before):
        raise AppError("В репозитории есть неизвестная история. Перезапись отменена.")
    run_git(["fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", "--", url, ref], work)
    if run_git(["rev-parse", "FETCH_HEAD"], work).stdout.strip() != before:
        raise AppError("Ветка изменилась во время проверки. Повтори попытку.")
    entries = run_git(["ls-tree", "-r", "-z", before], work).stdout.split("\0")
    actual = set()
    for entry in filter(None, entries):
        meta, _, path = entry.partition("\t")
        if not meta.startswith("100644 blob "):
            raise AppError("В рабочей ветке найдены неожиданные файлы. Ничего не изменено.")
        actual.add(path)
    if actual != GENERATED_FILES:
        raise AppError("В рабочей ветке найдены посторонние файлы. Ничего не изменено.")
    counter = run_git(["show", f"{before}:commit-counter.txt"], work).stdout.strip()
    log = run_git(["show", f"{before}:activity-log.txt"], work).stdout
    if not counter.isascii() or not counter.isdigit() or not log.startswith("GitHub Art Activity log\n"):
        raise AppError("Содержимое не похоже на результат GitHub Art Activity. Ничего не изменено.")
    return before


def load_presets():
    if not PRESETS_PATH.exists():
        return {}
    try:
        data = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        raise AppError("Не удалось прочитать presets.json. Проверь файл пресетов.")


def save_preset(payload):
    name = str(payload.get("name", "")).strip()
    cells = payload.get("cells", [])
    try:
        commits_per_day = int(payload.get("commitsPerDay", 100))
    except (TypeError, ValueError):
        raise AppError("Некорректное число коммитов в пресете.")
    if not name or len(name) > 50:
        raise AppError("Название пресета должно содержать от 1 до 50 символов.")
    if not isinstance(cells, list) or len(cells) > 371:
        raise AppError("Некорректный рисунок пресета.")
    clean_cells = sorted({int(x) for x in cells if str(x).isdigit() and 0 <= int(x) <= 370})
    if not clean_cells:
        raise AppError("Нельзя сохранить пустой рисунок.")
    if commits_per_day < 1:
        raise AppError("Число коммитов на день должно быть не меньше 1.")
    presets = load_presets()
    presets[name] = {"cells": clean_cells, "commitsPerDay": commits_per_day}
    PRESETS_PATH.write_text(json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"name": name, "cells": clean_cells, "commitsPerDay": commits_per_day}


def git_identity():
    name = run_git(["config", "user.name"], ROOT, check=False).stdout.strip()
    email = run_git(["config", "user.email"], ROOT, check=False).stdout.strip()
    if not name or not email:
        raise AppError(
            "Не настроены имя или email Git. Выполни в CMD, подставив свои данные:\n"
            'git config --global user.name "ТВОЁ ИМЯ"\n'
            'git config --global user.email "EMAIL, ПОДТВЕРЖДЁННЫЙ В GITHUB"\n'
            "Затем перезапусти приложение. Email должен быть подтверждён в настройках GitHub."
        )
    return name, email


def validate_plan(payload):
    try:
        count = int(payload.get("commitsPerDay"))
        dates = sorted(set(str(d) for d in payload.get("dates", [])))
    except (TypeError, ValueError):
        raise AppError("Некорректные данные плана.")
    if count < 1:
        raise AppError("Число коммитов на день должно быть не меньше 1.")
    if not dates:
        raise AppError("Выбери хотя бы один день на календаре.")

    today = datetime.now().astimezone().date()
    earliest = today.fromordinal(today.toordinal() - 364)
    for date in dates:
        try:
            parsed = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            raise AppError(f"Некорректная дата: {date}")
        if parsed.isoformat() != date:
            raise AppError(f"Некорректная дата: {date}")
        if parsed > today:
            raise AppError(f"Дата {date} ещё не наступила. Будущие дни нельзя публиковать.")
        if parsed < earliest:
            raise AppError(f"Дата {date} находится за пределами текущего 365-дневного календаря.")

    total = len(dates) * count
    if total > MAX_COMMITS:
        raise AppError(f"За одну перезапись можно создать не больше {MAX_COMMITS} коммитов.")
    return today.year, count, dates, total


def fast_import_art(work, branch, name, email, dates, count):
    ref = f"refs/heads/{branch}"
    if any(c in value for value in (name, email) for c in "\r\n<>\0"):
        raise AppError("Имя или email в Git содержат недопустимые символы.")
    # An isolated Git repository keeps the new graph independent of the old one.
    total = len(dates) * count
    with tempfile.TemporaryFile() as instructions:
        def line(value):
            instructions.write(value.encode("utf-8") + b"\n")

        def data(value):
            raw = value.encode("utf-8")
            line(f"data {len(raw)}")
            instructions.write(raw + b"\n")

        sequence = 0
        log = ["GitHub Art Activity log\n"]
        for _ in range(count):
            for date in dates:
                sequence += 1
                stamp = int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
                log.append(f"{sequence}\t{date}\n")
                line(f"commit {ref}")
                line(f"mark :{sequence}")
                line(f"author {name} <{email}> {stamp} +0000")
                line(f"committer {name} <{email}> {stamp} +0000")
                data(f"Update activity art ({date}) #{sequence}")
                if sequence > 1:
                    line(f"from :{sequence - 1}")
                line("M 100644 inline commit-counter.txt")
                data(f"{sequence}\n")
                if sequence == total:
                    line("M 100644 inline activity-log.txt")
                    data("".join(log))
        instructions.seek(0)
        try:
            result = subprocess.run(
                ["git", "-c", "core.hooksPath=" + os.devnull, "fast-import", "--quiet"],
                cwd=work, env=git_env(), stdin=instructions, capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=120,
            )
        except subprocess.TimeoutExpired as exc:
            raise AppError("Не удалось подготовить новую историю вовремя. Старая не изменена.") from exc
        if result.returncode:
            raise AppError("Не удалось подготовить новую историю. Старая не изменена.")


def publish(payload):
    if not publish_lock.acquire(blocking=False):
        raise AppError("Перезапись уже выполняется.")
    try:
        _, count, dates, total = validate_plan(payload)
        name, email = git_identity()
        user = github_user()
        login = user["login"]
        target = f"{login}/{REPO_NAME}"
        if (not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login)
                or payload.get("confirmRepo") != target or payload.get("confirmReset") is not True):
            raise AppError("Подтверди удаление рабочего репозитория в интерфейсе. Если окно старое, обнови страницу.")
        path = repo_api_path(login)
        status, old_repo = github_request("GET", path)
        if status not in (200, 404):
            raise AppError("Не удалось проверить рабочий репозиторий.")
        branch = "main"
        url = repo_url(login)
        ref = f"refs/heads/{branch}"
        if status == 200:
            require_art_repo(old_repo, user)
            if (not old_repo.get("id") or not old_repo.get("permissions", {}).get("admin")
                    or old_repo.get("has_pages") or old_repo.get("forks_count")
                    or old_repo.get("open_issues_count")):
                raise AppError("Репозиторий не прошёл проверку удаления. Ничего не изменено.")
        with tempfile.TemporaryDirectory(prefix="github-art-") as work:
            run_git(["init", "--quiet", "--template="], work)
            old_branch = old_repo.get("default_branch") or "main"
            before = inspect_art_history(work, url, old_branch) if status == 200 else None
            fast_import_art(work, branch, name, email, dates, count)
            tip = run_git(["rev-parse", ref], work).stdout.strip()

            if status == 200:
                current_status, current_repo = github_request("GET", path)
                if (current_status != 200 or current_repo.get("id") != old_repo["id"]
                        or current_repo.get("default_branch") != old_repo.get("default_branch")
                        or current_repo.get("has_pages") or current_repo.get("forks_count")
                        or current_repo.get("open_issues_count")):
                    raise AppError("Рабочий репозиторий изменился во время подготовки. Ничего не удалено.")
                require_art_repo(current_repo, user)
                expected = [f"{before}\trefs/heads/{old_branch}"] if before else []
                current_refs = run_git(["ls-remote", "--refs", "--", url], work).stdout.splitlines()
                if current_refs != expected or not current_repo.get("permissions", {}).get("admin"):
                    raise AppError("Доступ или ветки изменились во время подготовки. Ничего не удалено.")
                deleted, _ = github_request("DELETE", path)
                if deleted != 204:
                    raise AppError("GitHub не подтвердил удаление. Новая запись не начата.")

            try:
                repo = create_art_repo(user)
            except AppError as exc:
                if status == 200:
                    raise AppError(f"Старый репозиторий удалён, но новый не создан. Проверь GitHub и повтори публикацию. {exc}") from exc
                raise
            if not repo.get("id") or repo["id"] == old_repo.get("id"):
                raise AppError("GitHub не подтвердил новый репозиторий. Записи не было.")
            new_ref = f"refs/heads/{repo.get('default_branch') or branch}"
            try:
                run_git(["check-ref-format", new_ref], work)
                if run_git(["ls-remote", "--refs", "--", url], work).stdout.splitlines():
                    raise AppError("В новом репозитории неожиданно появились ветки или теги.")
                run_git(["push", "--", url, f"{ref}:{new_ref}"], work, timeout=120)
                published = run_git(["ls-remote", "--refs", "--", url, new_ref], work).stdout.strip()
                if published != f"{tip}\t{new_ref}":
                    raise AppError("Удалённый коммит не совпал с подготовленным.")
            except AppError as exc:
                raise AppError(f"Новый репозиторий создан, но запись не подтверждена. Проверь его перед повтором. {exc}") from exc
        return {
            "message": f"Рисунок записан в чистый приватный репозиторий. Коммитов: {total}. График GitHub может обновиться не сразу.",
            "repo": target, "days": len(dates), "total": total,
        }
    finally:
        publish_lock.release()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, fmt, *args):
        print("[HTTP]", fmt % args)

    def send_json(self, data, code=200):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/status":
            git_ok = shutil.which("git") is not None
            token_set = bool(os.environ.get("GITHUB_TOKEN", "").strip())
            account = None
            authenticated = False
            error = None
            if token_set:
                try:
                    account = github_user().get("login")
                    authenticated = True
                except Exception as e:
                    error = str(e)
            self.send_json({
                "ok": True,
                "git": git_ok,
                "authenticated": authenticated,
                "tokenConfigured": token_set,
                "account": account,
                "target": f"{account}/{REPO_NAME}" if account else None,
                "error": error,
            })
            return
        if path == "/api/presets":
            try:
                self.send_json({"ok": True, "presets": load_presets()})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
            return
        if path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        if (host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                or self.headers.get("Origin") != f"http://{host}"
                or self.headers.get_content_type() != "application/json"):
            self.send_json({"ok": False, "error": "Запрос разрешён только из локальной вкладки приложения."}, 403)
            return
        path = urlparse(self.path).path
        if path not in (
            "/api/plan", "/api/publish-reset", "/api/presets/save", "/api/presets/delete",
        ):
            self.send_json({"ok": False, "error": "Неизвестный API-маршрут."}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 1_000_000:
                raise AppError("Слишком большой запрос.")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise AppError("Некорректный формат запроса.")
            if path == "/api/plan":
                year, count, dates, total = validate_plan(payload)
                self.send_json({
                    "ok": True, "year": year, "days": len(dates),
                    "commitsPerDay": count, "total": total, "dates": dates,
                })
            elif path == "/api/publish-reset":
                self.send_json({"ok": True, **publish(payload)})
            elif path == "/api/presets/save":
                self.send_json({"ok": True, "preset": save_preset(payload)})
            elif path == "/api/presets/delete":
                name = str(payload.get("name", "")).strip()
                presets = load_presets()
                if name not in presets:
                    raise AppError("Такого пресета нет.")
                del presets[name]
                PRESETS_PATH.write_text(json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")
                self.send_json({"ok": True, "name": name})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, 400)


if __name__ == "__main__":
    if not shutil.which("git"):
        print("ОШИБКА: Git не найден в PATH.")
        raise SystemExit(1)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"GitHub Art Activity открыт: http://{HOST}:{PORT}")
    print("Остановить сервер: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        server.server_close()
