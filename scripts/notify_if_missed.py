#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OUHS SWIM TEAM ロスター: 週次チェックの「見張り役」。

週次チェック（run_check.ps1 / check_and_update.py）は、実行予定時刻に
このパソコンの電源が入っていなければそもそも実行されない（意図的な仕様。
「スキップして翌週に繰り越す」という運用のため）。そのため、スクリプト
自身の中から「今週は実行されませんでした」と報告することはできない。

この check_missed_run.ps1 / notify_if_missed.py は、それとは別に
「パソコンを起動・ログインしたとき」に動くよう登録しておく、別のタスク。
最後に週次チェックが実際に動いた時刻（last_run.log の更新日時）を見て、
既定の週次スケジュールから見て明らかに間隔が空きすぎていたら
（既定: 8日以上。週1回・7日間隔に1日の猶予を足した値）、LINEで知らせる。

同じ「見逃し期間」について何度も重複通知しないよう、最後に通知した
last_run.log の更新時刻を状態ファイル（.watchdog_state.json）に記録し、
前回通知時から last_run.log が更新されていない場合は再通知しない
（＝パソコンを何度再起動しても、同じ見逃しについて毎回通知が来る、
ということは起きない）。

2026-11追加: 上の「間隔が空きすぎ」チェックだけでは、「ファイルは更新された
（＝実行はされた）が、途中でクラッシュして最後まで完走していない」という
事故（ある週、2人目の選手からChromiumがクラッシュし、以降46人全員が
失敗し続けた上、プロセス自体も完了処理の前に落ちた）を検知できない。
last_run.log が最近更新されていれば「しきい値以内だから問題なし」と
判定してしまい、実際には大部分が失敗していても気付けなかった。

そのため、「間隔が空きすぎ」チェックとは別に、「最後の実行ログの中身に
`EXIT:`という行（check_and_update.pyが処理を最後まで完了した時だけ書き込む
マーカー）があるかどうか」も確認する。無ければ「実行はされたが完走して
いない」とみなし、間隔のしきい値に関係なく別内容でLINE通知する
（まだ実行中の可能性を考慮し、ログの更新から一定時間
〔既定30分、WATCHDOG_MIN_AGE_MINUTES〕経っていない場合はこの判定をスキップ
する）。こちらも状態ファイルに別キーで記録し、同じ異常終了について
重複通知はしない。

環境変数:
  LINE_CHANNEL_ACCESS_TOKEN  LINE Messaging APIのチャネルアクセストークン
                             （未設定ならログ出力のみでLINE通知はスキップ）
  WATCHDOG_THRESHOLD_DAYS    見逃し判定のしきい値（日数）。省略時 8
  WATCHDOG_MIN_AGE_MINUTES   「完走したか」判定を行うまでの、ログ更新からの
                             最低経過時間（分）。省略時 30（実行中の誤判定防止）
  LOG_PATH                   チェックするログファイルのパス。省略時 "last_run.log"
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from line_notify import send_line_broadcast  # noqa: E402

LOG_PATH = os.environ.get("LOG_PATH", "last_run.log")
STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".watchdog_state.json")
THRESHOLD_DAYS = float(os.environ.get("WATCHDOG_THRESHOLD_DAYS", "8"))
MIN_AGE_MINUTES_FOR_COMPLETION_CHECK = float(os.environ.get("WATCHDOG_MIN_AGE_MINUTES", "30"))


def log(msg):
    print(msg, flush=True)


def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
    except Exception as e:
        log(f"状態ファイルの保存に失敗しました（通知自体には影響しません）: {e}")


def log_has_clean_exit(log_path):
    """last_run.logの中に、check_and_update.pyが処理を最後まで完了した時だけ
    書き込む「EXIT: ...」という行があるかどうかを返す。無ければ、クラッシュや
    強制終了など何らかの理由で、途中でプロセスが終わったことを意味する。
    読み込み自体に失敗した場合はNone（判定不能）を返す。"""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception:
        return None
    return "EXIT:" in content


def main():
    if not os.path.exists(LOG_PATH):
        log(f"{LOG_PATH} がまだ存在しません（週次チェックが一度も実行されていない可能性）。"
            "初回セットアップ直後であれば問題ありません。")
        return

    last_run_mtime = os.path.getmtime(LOG_PATH)
    last_run_dt = datetime.datetime.fromtimestamp(last_run_mtime)
    now = datetime.datetime.now()
    elapsed_days = (now - last_run_dt).total_seconds() / 86400.0
    elapsed_minutes = elapsed_days * 24 * 60

    log(f"最後に週次チェックが実行されたのは {last_run_dt:%Y-%m-%d %H:%M:%S}"
        f"（{elapsed_days:.1f}日前）です。しきい値: {THRESHOLD_DAYS}日。")

    state = load_state()

    # --- チェック1: 前回の実行から間隔が空きすぎていないか ---
    if elapsed_days > THRESHOLD_DAYS:
        if state.get("last_notified_for_mtime") != last_run_mtime:
            text = (
                "⚠️ OUHS SWIM TEAM ロスター自動チェック\n"
                f"前回の実行から{elapsed_days:.1f}日経過しています"
                f"（前回実行: {last_run_dt:%Y-%m-%d %H:%M}）。\n"
                "この間、パソコンの電源が入っていなかったため、"
                "週次チェックが実行できなかった可能性があります。\n"
                "次回パソコン起動時に、通常どおりの週次スケジュールで"
                "自動的にチェックが再開されます。"
            )
            sent = send_line_broadcast(text)
            if sent:
                state["last_notified_for_mtime"] = last_run_mtime
                save_state(state)
        else:
            log("この見逃し期間については既に通知済みのため、再通知はしません"
                "（次回、週次チェックが実際に実行されればリセットされます）。")
    else:
        log("しきい値以内なので、「間隔が空きすぎ」の通知は不要です。")

    # --- チェック2（間隔とは別枠）: 前回の実行は最後まで完走したか ---
    # 「間隔はしきい値以内（＝最近実行された）」であっても、その実行自体が
    # 完走したとは限らない（2026-11、2人目の選手からクラッシュし続け、
    # プロセスごと完了処理の前に終了した事故）。ログ更新直後はまだ実行中の
    # 可能性があるため、一定時間経ってから判定する。
    if elapsed_minutes < MIN_AGE_MINUTES_FOR_COMPLETION_CHECK:
        log(f"前回のログ更新からまだ{elapsed_minutes:.0f}分しか経っていないため、"
            "完走チェックは行いません（実行中の可能性があるため）。")
        return

    clean_exit = log_has_clean_exit(LOG_PATH)
    if clean_exit is None:
        log("ログファイルの中身を読み込めなかったため、完走チェックはスキップします。")
        return
    if clean_exit:
        log("前回の実行は正常に完了しています（EXIT行を確認しました）。")
        return

    if state.get("last_notified_crash_for_mtime") == last_run_mtime:
        log("この異常終了については既に通知済みのため、再通知はしません"
            "（次回、週次チェックが実際に完走すればリセットされます）。")
        return

    crash_text = (
        "⚠️ OUHS SWIM TEAM ロスター自動チェック\n"
        f"前回の実行（{last_run_dt:%Y-%m-%d %H:%M}開始）が、"
        "途中で異常終了したようです（完了の記録がログにありません）。\n"
        "パソコンがスリープに入った、ブラウザがクラッシュした等が"
        "考えられます。last_run.log を確認してください。"
    )
    sent = send_line_broadcast(crash_text)
    if sent:
        state["last_notified_crash_for_mtime"] = last_run_mtime
        save_state(state)


if __name__ == "__main__":
    main()
