"""ローカル操作係（local_operator）。

ユーザーの Windows ゲーミング PC 上で動く「目と手足」担当のパッケージ。
画面を高速に読み取り、連続入力とスタック検知を行い、
頭脳（Muse）からは JSON ファイル経由で高レベルのゴールを受け取る。

安全のため既定は dry-run（実入力を送らない）。詳細は docs/LOCAL_OPERATOR_DESIGN.md。
"""

__version__ = "0.3.5"
