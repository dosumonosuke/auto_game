このフォルダに、画面上で探したいボタンの切り抜き画像（PNG）を入れると、
steps.json の find_image ステップで使えます。

例：templates/mail_icon.png を作って、steps.json に
{"action": "find_image", "template": "mail_icon.png", "timeout": 30}
と書くと、その画像が画面に出るまで待って、見つけたらクリックします。

v0.1 の標準手順は座標クリック（points.json）だけで構成してあり、
テンプレート画像は必須ではありません。座標が合わない画面向けの予備手段です。
