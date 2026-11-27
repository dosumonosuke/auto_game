# 新しい自動化の追加方法

1. この `generic_template` フォルダを `automations/` の中に別名でコピーする（例：`automations/grablue_daily`）
2. `automation.json` の id / title / target / description を書き換える（id はフォルダ名と一致させる）
3. `config.json` に対象ソフトの実行ファイルのパスなどを設定する
4. `points.json` に、クリックするボタンの名前と説明を登録する（座標は仮でよい）
5. `steps.json` にタスクと手順を書く
6. 対象ソフトを開いた状態で校正する：
   `python calibrate.py --dir automations/<フォルダ名>`
7. 検証とドライラン：
   `python launcher.py --automation <id> --validate`
   `python launcher.py --automation <id> --dry-run`
8. 問題なければランチャーの一覧に自動で表示されるようになる

注意：
- 対象ソフトの利用規約で自動操作・第三者ツールが禁止されていないか先に確認すること
- 課金・ガチャなど取り消せない操作のタスクは作らないこと（エンジン側でもIDに gacha / warp / fuel / purchase 等が入ると実行を拒否する）
- templates/ には画像認識用の切り抜き画像、logs/ には実行ログが入る
