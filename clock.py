"""Часы: в заданное время (МСК) ставят метку в закрытом репозитории, и там запускается нужная проверка.
Ничего о содержании проверок здесь нет. Ошибка часов не должна мешать основному боту."""
import os, subprocess, tempfile, time
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
# (режим, с какого времени, до какого ещё имеет смысл, дни недели)
PLAN = [("morning", "11:05", "12:30", range(7)), ("recheck", "16:00", "17:00", range(7)), ("evening", "17:55", "18:40", range(5))]
START = "20261223"  # до этой даты проверки шли с компьютера
done, retry_at = set(), 0


# Просрочки и без дел (Оксана 28.12): метки prosr-* в репозитории просрочек (PROSR_KEY / PROSR_REPO)
PROSR = [("okk", "09:00", "10:30", range(5)), ("okk", "10:30", "12:00", (5, 6)), ("okk", "17:00", "18:00", range(7))]
PROSR_FROM = "202612281031"  # утро 28.12 уже отправлено вручную
PROSR_PAGE = range(8, 21)  # страница — каждый час 8:05–20:50


def push_tag(tag, key_env="CLOCK_KEY", repo_env="CLOCK_REPO"):
    """True — метка есть (поставили сейчас или уже стояла)."""
    with tempfile.TemporaryDirectory() as d:
        key = os.path.join(d, "k")
        with open(key, "w", newline="\n") as f:
            f.write(os.environ[key_env].strip() + "\n")
        os.chmod(key, 0o600)
        env = dict(os.environ, GIT_SSH_COMMAND=f'ssh -i "{key}" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new')
        run = lambda *a: subprocess.run(["git", *a], cwd=d, env=env, timeout=60, capture_output=True, text=True)
        url = "git@github.com:" + os.environ[repo_env] + ".git"
        if tag in run("ls-remote", "--tags", url, tag).stdout:
            return True
        ok = run("clone", "-q", "--depth", "1", url, "r").returncode == 0
        return ok and run("-C", "r", "push", "-q", "origin", f"HEAD:refs/tags/{tag}").returncode == 0


def tick_prosr(now, push=push_tag):
    if not (os.environ.get("PROSR_KEY") and os.environ.get("PROSR_REPO")):
        return
    hm, tags = now.strftime("%H:%M"), []
    for mode, a, b, days in PROSR:
        if now.weekday() in days and a <= hm <= b and f"{now:%Y%m%d}{a.replace(':', '')}" >= PROSR_FROM:
            tags.append(f"prosr-okk-{now:%Y%m%d}-{a.replace(':', '')}")
    if now.hour in PROSR_PAGE and 5 <= now.minute <= 50:
        tags.append(f"prosr-page-{now:%Y%m%d%H}")
    for tag in tags:
        if tag in done:
            continue
        try:
            ok = push(tag, "PROSR_KEY", "PROSR_REPO")
        except Exception:
            ok = False
        if ok:
            done.add(tag)


def tick(now=None, push=push_tag):
    global retry_at
    now = now or datetime.now(MSK)
    try:
        tick_prosr(now, push)
    except Exception:
        pass
    if not os.environ.get("CLOCK_KEY") or time.time() < retry_at:
        return
    if now.strftime("%Y%m%d") < START:
        return
    for mode, a, b, days in PLAN:
        tag = f"duty-{mode}-{now:%Y%m%d}"
        if now.weekday() in days and a <= now.strftime("%H:%M") <= b and tag not in done:
            try:
                ok = push(tag)
            except Exception:
                ok = False
            if ok:
                done.add(tag)
            else:
                retry_at = time.time() + 60
