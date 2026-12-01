# SBIの逆指値・OCO・IFDOCOの発注準備（dry run）

注文を**確認画面まで**準備し、内容を照合して停止します。**発注はしません。**
`submit=True`（実際の発注）は実装していません。指定すると、画面に触れる前に `NotImplementedError` になります。

## API

`STOCK`（`read_only=False`）で利用します。数量は**株数**で、売買単位の倍数にします。

| メソッド | 内容 |
| --- | --- |
| `place_stop_sell(code, quantity, trigger_price, limit_price=None, expires_on=None, submit=False)` | 保有株の逆指値の売り |
| `place_oco_sell(code, quantity, take_profit, stop_trigger, stop_limit=None, expires_on=None, submit=False)` | 利確の指値と損切りの逆指値（OCO）の売り |
| `place_buy_ifdoco(code, quantity, take_profit, stop_trigger, limit_price=None, stop_limit=None, expires_on=None, submit=False)` | 買いと、約定後の売りOCO（IFDOCO） |

- `limit_price` / `stop_limit` を省略すると成行です。
- `expires_on`（`datetime.date`）を省略すると当日中、指定すると期間指定です。画面の選択肢にない日付はエラーです。
- 売りは**特定預り**の保有が1件で、売却可能株数が足りる場合だけ進みます。IFDOCOは特定預りを選択します。
- 戻り値 `PreparedOrder` の `rows` は確認画面の項目と値です。IFDOCOは買い側を `IFD1/`、売りOCO側を
  `IFD2/` で始まる項目名にします。
- IFDOCOでは、期間が権利付き最終日と権利落ち日をまたぐと、買いの約定後にOCOが発注されない場合があります。
  約定後に損切り注文の有無を照会してください。

## 安全のための動き

- 注文入力画面で押すのは「注文確認画面へ」だけです。「確認画面を省略」を外し、即時発注のボタンが表示されて
  いないことを確認してから押します。確認画面では何も押しません。
- 画面が想定と違う場合は `OrderFormError`（発注していない）です。確認画面に到達した後で照合できない場合は
  `UnverifiedConfirmation`（`OrderFormError` の一種）で、ブラウザーは確認画面のままです。
- 確認画面の代わりに受付画面が表示された場合は `ActionOutcomeUnknown` です。注文照会を確認してください。
- 終了時のブラウザーは確認画面のままです。**「注文発注」を押すと実際に発注されます。**

## 逆指値とOCOの訂正（確認画面まで）

| メソッド | 内容 |
| --- | --- |
| `modify_stop_sell(order_id, trigger_price, limit_price=None, submit=False)` | 逆指値の売りの条件の訂正 |
| `modify_oco_sell(order_id, take_profit, stop_trigger, stop_limit=None, submit=False)` | OCOの売りの利確と損切りの訂正 |

- `order_id` は `list_orders()` の注文番号（文字列）です。
- 指定した価格で**条件全体を置き換えます**。`limit_price` / `stop_limit` を省略すると成行になります。
  株数と期間は変更しません。
- 注文照会で番号・種類（逆指値またはOCO）・現物売を確認し、開いた訂正画面の注文番号・取引・市場・未約定株数が
  一致する場合だけ入力します。注文照会に読み取れない種類の注文（IFDOCOなど）や約定の行があると中止します。
- 確認画面では、「ご注文内容」の注文種別・取引・注文番号・銘柄コード・市場・注文株数・未約定株数が注文照会と
  一致し、「訂正注文内容」の項目が指定した条件だけである場合に、`PreparedModification`（`rows` が注文、
  `changes` が訂正後の条件）を返します。OCOは期間が注文期間と同じことも確認します。
- 一致しない場合は `UnverifiedConfirmation` です。`submit=True` は `NotImplementedError` です。
- 訂正は確定しません。**確認画面で「注文発注」を押すと実際に訂正されます。**
- 注文照会の条件の行から、価格が「以下」になると発動すると読み取れる注文だけが対象です。「以上」の注文と、
  条件の行を読み取れない注文は対象外です。
- 逆指値とOCOの売り（どちらも損切りは成行）の訂正は、2026年12月1日に実画面で確認画面までの照合に成功して
  います。指値の損切りへの訂正は実画面で未確認です。

## 実画面での確認

IFDOCO（買いの指値、損切りは成行、当日中）は、2026年11月29日に実画面で確認画面までの照合に成功しています。
逆指値の売りとOCOの売り（どちらも損切りは成行、当日中）も、2026年11月29日と30日に確認画面までの照合に
成功しています。その後に追加した注文種別・市場・当日の期間の照合は、採取した画面の構造で確認しています。
指値の損切りと期間指定は実画面で未確認です。照合に失敗しても発注はしません。

```powershell
python samples/sbi_order_form_check.py oco --env-file <.envのパス> --code <銘柄コード> --quantity <株数> --take-profit <利確> --stop <発動価格>
```

`stop`（逆指値）と `ifdoco` も同様です。`--help` で引数を確認できます。手動でログインしてからEnterを押します。
取引パスワードは `.env` の `sbi_trade_password` を使います。通常の出力は項目名だけです。`--show` の出力は
口座情報なので共有しないでください。終了前に、表示中の画面の構造を匿名化して `logs/sbi_screen_survey/` に保存します。

```powershell
python -m unittest discover -s tests/offline -p "sbi_order_forms_test.py" -v
```

<!-- markdownlint-disable-file MD013 MD043 -->
