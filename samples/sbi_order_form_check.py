"""Prepare one stop, OCO or IFDOCO order up to the confirmation screen, after you log in by hand. No order is placed."""

# The screen which is shown at the end is also saved as an anonymized structure (see docs/sbi-screen-survey.md),
# so that a screen which didn't match can be examined. Only labels are printed unless --show is given.

import argparse
import datetime
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
# Use this checkout, even when another one is installed in editable mode.
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "samples"))

from finance_client.sbi.sbi_util.sbi_util.env import load_sbi_env  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.order_forms import OrderFormError, UnverifiedConfirmation  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.rpa import STOCK  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.screen_survey import capture  # noqa: E402
from sbi_screen_survey import save  # noqa: E402


def parse(argv=None):
    parser = argparse.ArgumentParser(description="手動ログイン後に、注文を確認画面まで準備します（発注しません）")
    parser.add_argument("order", choices=("stop", "oco", "ifdoco"), help="stop: 逆指値の売り / oco: OCOの売り / ifdoco: 買い＋売りOCO")
    parser.add_argument("--code", required=True, help="銘柄コード")
    parser.add_argument("--quantity", type=int, required=True, help="株数（売買単位の倍数）")
    parser.add_argument("--stop", type=float, required=True, help="逆指値の発動価格（この価格以下）")
    parser.add_argument("--stop-limit", type=float, help="発動後の指値。省略すると成行")
    parser.add_argument("--take-profit", type=float, help="利確の指値（oco / ifdoco で必須）")
    parser.add_argument("--price", type=float, help="ifdoco の買いの指値。省略すると成行")
    parser.add_argument("--expires", type=datetime.date.fromisoformat, help="期限 YYYY-MM-DD。省略すると当日中")
    parser.add_argument("--env-file", help="Chromeの設定と取引パスワードを読む.env")
    parser.add_argument("--show", action="store_true", help="確認画面の値も表示する（口座情報なので共有しないでください）")
    args = parser.parse_args(argv)
    if args.order != "stop" and args.take_profit is None:
        parser.error("--take-profit が必要です")
    if args.order != "ifdoco" and args.price is not None:
        parser.error("--price は ifdoco だけで使います")
    if args.order == "stop" and args.take_profit is not None:
        parser.error("--take-profit は stop では使いません")
    return args


def prepare(stock, args, report=print):
    """Run the dry run for the parsed arguments. Returns True if the confirmation screen was verified."""
    try:
        if args.order == "stop":
            result = stock.place_stop_sell(args.code, args.quantity, args.stop, args.stop_limit, args.expires, submit=False)
        elif args.order == "oco":
            result = stock.place_oco_sell(args.code, args.quantity, args.take_profit, args.stop, args.stop_limit, args.expires,
                                          submit=False)
        else:
            result = stock.place_buy_ifdoco(args.code, args.quantity, args.take_profit, args.stop, args.price, args.stop_limit,
                                            args.expires, submit=False)
    except UnverifiedConfirmation as error:  # a kind of OrderFormError, but the confirmation screen is left open
        report("確認画面まで進みましたが、内容は照合していません。発注していません。")
        report(f"理由: {error}")
        report("ブラウザーは確認画面のままです。「注文発注」は押さないでください（押すと実際に発注されます）。")
        return False
    except OrderFormError as error:
        report(f"準備を中止しました（発注していません）: {error}")
        return False
    except Exception as error:  # Messages from the browser may contain account data.
        report(f"失敗しました: {type(error).__name__}。注文照会で注文の有無を確認してください。")
        return False
    report("確認画面まで進み、内容を照合しました。発注していません。")
    report("確認画面の項目: " + " / ".join(result.rows))
    if args.show:
        for label, value in result.rows.items():
            report(f"  {label}: {value}")
    return True


def main():
    args = parse()
    if args.env_file:
        if not Path(args.env_file).is_file():
            sys.exit("--env-file のファイルがありません")
        load_sbi_env(args.env_file)
    stock = STOCK(read_only=False, auto_login=False)
    try:
        input("開いたChromeで手動でログインし、ログイン後の画面が表示されたらEnter: ")
        succeeded = prepare(stock, args)
        try:
            screen = capture(getattr(stock.driver, "raw_driver", stock.driver))
            path = save(ROOT / "logs" / "sbi_screen_survey", f"{args.order}_check", screen)
            print(f"表示中の画面の構造を保存しました: {path}")
        except Exception as error:
            print(f"画面の構造は保存できませんでした: {type(error).__name__}")
        input("画面を確認したらEnterで終了します。「注文発注」は押さないでください: ")
    finally:
        stock.driver.quit()
        del stock.driver
    sys.exit(0 if succeeded else 1)


if __name__ == "__main__":
    main()
