"""Record the anonymized structure of SBI screens which you open by hand.

The script opens Chrome and reads only the page shown in that tab when you ask it to.
It never logs in, navigates between screens, clicks or types. See docs/sbi-screen-survey.md.
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
# Use this checkout, even when another one is installed in editable mode.
sys.path.insert(0, str(ROOT / "src"))

from finance_client.sbi.sbi_util.sbi_util import utils  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.chrome_session import chrome_options, open_chrome  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.env import load_sbi_env  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.screen_survey import ScreenSurveyError, capture  # noqa: E402


def save(directory, name, screen):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{datetime.now():%Y%m%d_%H%M%S}_{name}.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump({"screen": name, **screen}, stream, ensure_ascii=False, indent=1)
    return path


def run(driver, directory, ask=input, report=print):
    while True:
        try:
            name = ask("画面を開いたら名前（半角英数字と _）を入力してEnter。終了は q: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if name == "q":
            return
        if not re.fullmatch(r"[a-z0-9_]{1,40}", name):
            report("名前は半角英数字と _ の40文字以内で入力してください。")
            continue
        try:
            screen = capture(driver)
            path = save(directory, name, screen)
        except ScreenSurveyError:
            report("SBIのHTTPSページではないため、保存しませんでした。")
        except Exception as error:  # Messages from the browser may contain page content.
            report(f"保存できませんでした: {type(error).__name__}")
        else:
            report(f"保存しました: {path}" + ("（要素が多いため途中まで）" if screen["truncated"] else ""))


def main():
    parser = argparse.ArgumentParser(description="手動で開いたSBI画面の構造を匿名化して保存します（参照のみ）")
    parser.add_argument("--env-file", help="Chromeの設定を読む.env（例: 元のcheckoutの.env）")
    parser.add_argument("--output", default=str(ROOT / "logs" / "sbi_screen_survey"))
    args = parser.parse_args()
    if args.env_file:
        if not Path(args.env_file).is_file():
            parser.error("--env-file のファイルがありません")
        load_sbi_env(args.env_file)
    options = chrome_options()
    if options.debugger_address:
        print("起動中のChromeに接続し、このスクリプト用のタブを開きます。")
    else:
        profile = next((a.split("=", 1)[1] for a in options.arguments if a.startswith("--user-data-dir=")), "")
        print(f"使用するChromeプロファイル: {profile}")
    driver = open_chrome()
    try:
        driver.get(utils.URL)
        print("このChromeのタブで手動でログインし、記録する画面を開いてください。発注ボタンは押さないでください。")
        run(driver, Path(args.output))
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
