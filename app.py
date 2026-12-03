from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
WORK = ROOT / "work-repo"
REPO_NAME = "GitHub-Art-Activity"
HOST = "127.0.0.1"
PORT = 8765
PRESETS_PATH = ROOT / "presets.json"
GENERATED_WORK_FILES = {".git", "activity-log.txt", "commit-counter.txt"}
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


def run_git(args, cwd=None, env=None, check=True):
    if not shutil.which("git"):
        raise AppError("Git не найден. Установи Git for Windows.")
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd or ROOT),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if check and result.returncode != 0:
        message = (result.stderr or result.stdout or "Команда Git завершилась с ошибкой").strip()
        raise AppError(message)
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


def local_repo_ready():
    return is_valid_local_repo()


def is_valid_local_repo():
    return (
        (WORK / ".git").is_dir()
        and run_git(["rev-parse", "--git-dir"], WORK, check=False).returncode == 0
    )


def is_safe_stale_work_dir():
    if not WORK.is_dir():
        return False
    return {entry.name for entry in WORK.iterdir()} <= GENERATED_WORK_FILES


def ensure_repo():
    user = github_user()
    login = user["login"]
    status, repo = github_request("GET", repo_api_path(login))
    created = False
    if status == 404:
        _, repo = github_request("POST", "/user/repos", {
            "name": REPO_NAME,
            "description": "Generated contribution-calendar artwork",
            "private": True,
            "auto_init": False,
        })
        created = True

    expected_url = repo_url(login)
    if WORK.exists():
        if not is_valid_local_repo():
            if not is_safe_stale_work_dir():
                raise AppError(
                    f"Папка {WORK} не является рабочим Git-репозиторием и содержит неизвестные файлы. "
                    "Переименуй её вручную, чтобы не потерять данные."
                )
            shutil.rmtree(WORK)
        else:
            origin = run_git(["remote", "get-url", "origin"], WORK, check=False)
            current_origin = origin.stdout.strip().rstrip("/").lower().removesuffix(".git")
            expected_origin = expected_url.lower().removesuffix(".git")
            if origin.returncode != 0 or current_origin != expected_origin:
                if origin.returncode != 0 and is_safe_stale_work_dir():
                    shutil.rmtree(WORK)
                else:
                    raise AppError(
                        f"Папка work-repo привязана к другому origin: {origin.stdout.strip() or '(не задан)'}.\n"
                        "Чтобы не затронуть чужой репозиторий, автоматическая замена отменена."
                    )
    if not WORK.exists():
        clone = subprocess.run(
            ["git", "clone", expected_url, str(WORK)],
            cwd=str(ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if clone.returncode != 0:
            raise AppError(
                "Не удалось клонировать репозиторий через Git.\n"
                "Если GitHub создал репозиторий только что, подожди несколько секунд и повтори.\n"
                "Если запросит вход, настрой Git Credential Manager для GitHub.\n\n"
                + (clone.stderr or clone.stdout).strip()
            )
    return {"created": created, "repo": f"{login}/{REPO_NAME}", "path": str(WORK), "account": login}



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


def delete_repo():
    if not publish_lock.acquire(blocking=False):
        raise AppError("Нельзя удалять репозиторий, пока выполняется публикация.")
    try:
        user = github_user()
        login = user["login"]
        expected_url = repo_url(login).lower().removesuffix(".git")
        if WORK.exists():
            if is_valid_local_repo():
                origin = run_git(["remote", "get-url", "origin"], WORK, check=False)
                current_origin = origin.stdout.strip().lower().removesuffix(".git")
                if origin.returncode != 0 or current_origin != expected_url:
                    if not (origin.returncode != 0 and is_safe_stale_work_dir()):
                        raise AppError(f"Локальная папка work-repo привязана к другому репозиторию ({current_origin or 'origin не задан'}). Удаление отменено.")
            elif not is_safe_stale_work_dir():
                raise AppError(f"Папка {WORK} не является рабочим Git-репозиторием и содержит неизвестные файлы. Она не удалена.")
        status, _ = github_request("GET", repo_api_path(login))
        if status != 404:
            github_request("DELETE", repo_api_path(login))
        if WORK.exists():
            shutil.rmtree(WORK)
        return {"repo": f"{login}/{REPO_NAME}", "deletedRemote": status != 404, "deletedLocal": True}
    finally:
        publish_lock.release()


def clean_local_project():
    if not publish_lock.acquire(blocking=False):
        raise AppError("Нельзя очищать проект, пока выполняется публикация.")
    try:
        user = github_user()
        login = user["login"]
        expected_url = repo_url(login).lower().removesuffix(".git")
        if WORK.exists():
            if is_valid_local_repo():
                origin = run_git(["remote", "get-url", "origin"], WORK, check=False)
                current_origin = origin.stdout.strip().lower().removesuffix(".git")
                if origin.returncode != 0 or current_origin != expected_url:
                    if not (origin.returncode != 0 and is_safe_stale_work_dir()):
                        raise AppError(
                            f"Локальная папка work-repo привязана к другому репозиторию "
                            f"({current_origin or 'origin не задан'}). Очистка отменена."
                        )
            elif not is_safe_stale_work_dir():
                raise AppError(f"Папка {WORK} не является рабочим Git-репозиторием и содержит неизвестные файлы. Она не удалена.")
            shutil.rmtree(WORK)
        return {"path": str(WORK), "deletedLocal": True}
    finally:
        publish_lock.release()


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
    return today.year, count, dates, total


def fast_import_commits(branch, name, email, dates, count, log_content, old_count):
    ref = f"refs/heads/{branch}"
    import_ref = "refs/heads/github-art-import"
    has_parent = run_git(["rev-parse", "--verify", ref], WORK, check=False).returncode == 0
    run_git(["update-ref", "-d", import_ref], WORK, check=False)
    process = subprocess.Popen(
        ["git", "fast-import", "--quiet"],
        cwd=str(WORK),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    current_count = old_count
    log_lines = [log_content]
    mark = 0
    total_commits = len(dates) * count

    def write_data(stream, value):
        data = value.encode("utf-8")
        stream.write(f"data {len(data)}\n".encode("ascii"))
        stream.write(data)
        stream.write(b"\n")

    try:
        for index in range(count):
            for date in dates:
                current_count += 1
                log_lines.append(f"{current_count}\t{date}\n")
                mark += 1
                timestamp = int(
                    datetime.strptime(date, "%Y-%m-%d")
                    .replace(tzinfo=timezone.utc)
                    .timestamp()
                )
                stream = process.stdin
                stream.write(f"commit {import_ref}\nmark :{mark}\n".encode("ascii"))
                stream.write(f"author {name} <{email}> {timestamp} +0000\n".encode("utf-8"))
                stream.write(f"committer {name} <{email}> {timestamp} +0000\n".encode("utf-8"))
                write_data(stream, f"Update activity art ({date}) #{current_count}")
                if mark == 1 and has_parent:
                    stream.write(f"from {ref}\n".encode("ascii"))
                elif mark > 1:
                    stream.write(f"from :{mark - 1}\n".encode("ascii"))
                stream.write(b"M 100644 inline commit-counter.txt\n")
                write_data(stream, f"{current_count}\n")
                if mark == total_commits:
                    stream.write(b"M 100644 inline activity-log.txt\n")
                    write_data(stream, "".join(log_lines))
        process.stdin.close()
        process.stdin = None
        stderr = process.stderr.read().decode("utf-8", errors="replace")
        return_code = process.wait()
    except (BrokenPipeError, OSError):
        if process.stdin is not None:
            process.stdin.close()
        process.kill()
        stderr = process.stderr.read().decode("utf-8", errors="replace")
        process.wait()
        raise AppError(f"Не удалось быстро создать историю Git.\n{stderr.strip()}")
    if return_code != 0:
        raise AppError(f"Не удалось быстро создать историю Git.\n{stderr.strip()}")
    run_git(["update-ref", ref, import_ref], WORK)
    run_git(["update-ref", "-d", import_ref], WORK, check=False)
    run_git(["reset", "--hard", ref], WORK)
    return current_count


def publish(payload):
    if not publish_lock.acquire(blocking=False):
        raise AppError("Публикация уже выполняется.")
    try:
        year, count, dates, total = validate_plan(payload)
        ensure_repo()

        branch = run_git(["branch", "--show-current"], WORK, check=False).stdout.strip()
        if not branch:
            branch = "main"
            run_git(["checkout", "-b", branch], WORK)

        log_path = WORK / "activity-log.txt"
        counter_path = WORK / "commit-counter.txt"
        if not log_path.exists():
            log_path.write_text("GitHub Art Activity log\n", encoding="utf-8")
        if not counter_path.exists():
            counter_path.write_text("0\n", encoding="utf-8")

        old_count = int(counter_path.read_text(encoding="utf-8").strip() or "0")
        log_content = log_path.read_text(encoding="utf-8")
        if not log_content.endswith("\n"):
            log_content += "\n"
        name, email = git_identity()
        fast_import_commits(branch, name, email, dates, count, log_content, old_count)
        done = total

        push = run_git(["push", "-u", "origin", branch], WORK, check=False)
        if push.returncode != 0:
            raise AppError(
                "Коммиты созданы локально, но отправка на GitHub не удалась.\n"
                "Проверь Git Credential Manager и доступ к репозиторию.\n\n"
                + (push.stderr or push.stdout).strip()
            )
        user = github_user()
        return {
            "message": f"Отправлено коммитов: {done}.",
            "repo": f"{user['login']}/{REPO_NAME}",
            "days": len(dates),
            "total": total,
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
                "repoReady": local_repo_ready(),
                "error": error,
            })
            return
        if path == "/api/prepare":
            try:
                self.send_json({"ok": True, **ensure_repo()})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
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
        path = urlparse(self.path).path
        if path not in (
            "/api/plan", "/api/publish", "/api/presets/save", "/api/presets/delete",
            "/api/repo/delete", "/api/project/clean",
        ):
            self.send_json({"ok": False, "error": "Неизвестный API-маршрут."}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 1_000_000:
                raise AppError("Слишком большой запрос.")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if path == "/api/plan":
                year, count, dates, total = validate_plan(payload)
                self.send_json({
                    "ok": True, "year": year, "days": len(dates),
                    "commitsPerDay": count, "total": total, "dates": dates,
                })
            elif path == "/api/publish":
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
            elif path == "/api/repo/delete":
                self.send_json({"ok": True, **delete_repo()})
            elif path == "/api/project/clean":
                self.send_json({"ok": True, **clean_local_project()})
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
