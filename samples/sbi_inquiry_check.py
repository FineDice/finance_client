"""Read the SBI holding list and order inquiry once, after you log in by hand (read only)."""

# Only counts and error messages are printed unless --show is given, so that the output can be shared.

import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
# Use this checkout, even when another one is installed in editable mode.
sys.path.insert(0, str(ROOT / "src"))

from finance_client.sbi.sbi_util.sbi_util.env import load_sbi_env  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.inquiry import InquiryError  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.rpa import STOCK  # noqa: E402


def check(stock, show=False, report=print):
    """Run both inquiries and report each result. Returns True if both were read."""
    succeeded = True
    for label, read in (("保有照会", stock.list_holdings), ("注文照会", stock.list_orders)):
        try:
            items = read()
        except InquiryError as error:
            report(f"{label}: 読み取れませんでした: {error}")
            succeeded = False
        except Exception as error:  # Messages from the browser may contain account data.
            report(f"{label}: 失敗しました: {type(error).__name__}")
            succeeded = False
        else:
            report(f"{label}: 成功 {len(items)}件")
            if show:
                for item in items:
                    report(f"  {item}")
    return succeeded


def main():
    parser = argparse.ArgumentParser(description="手動ログイン後に、SBIの保有照会と注文照会を1回実行します（参照のみ）")
    parser.add_argument("--env-file", help="Chromeの設定を読む.env")
    parser.add_argument("--show", action="store_true", help="読み取った内容も表示する（口座情報なので共有しないでください）")
    args = parser.parse_args()
    if args.env_file:
        if not Path(args.env_file).is_file():
            parser.error("--env-file のファイルがありません")
        load_sbi_env(args.env_file)
    stock = STOCK(read_only=True, auto_login=False)
    try:
        input("開いたChromeで手動でログインし、ログイン後の画面が表示されたらEnter: ")
        succeeded = check(stock, args.show)
    finally:
        stock.driver.quit()
        del stock.driver
    sys.exit(0 if succeeded else 1)


if __name__ == "__main__":
    main()
