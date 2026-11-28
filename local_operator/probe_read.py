"""診断用プローブ: operator と同じ手順で commands.json を読めるか切り分ける。

リポジトリルートから実行する:
    py -m local_operator.probe_read

やること:
- 実行環境 (python / cwd) を表示
- load_config で実際の設定を読み、commands_file の値と存在確認の結果を表示
- local_operator フォルダの中身の一覧と、commands.json の生バイトを表示
- Operator を作り (安全のため dry_run=True に固定)、_read_commands() の戻り値を表示

読み取りだけで、コマンドは一切実行しない。実入力も送らない。
"""
from __future__ import annotations

import os
import sys


def main() -> None:
    print("=== probe_read ===")
    print("python:", sys.version)
    print("executable:", sys.executable)
    print("cwd:", os.getcwd())

    from .operator import Operator, load_config

    config = load_config("local_operator/config.json")
    print("dry_run in config:", config.get("dry_run"))
    cf = config["commands_file"]
    print("commands_file:", repr(cf))
    print("exists(commands_file):", os.path.exists(cf))
    print("exists(stop_file):", os.path.exists(config["stop_file"]))
    print("exists(status_file):", os.path.exists(config["status_file"]))
    try:
        names = sorted(os.listdir("local_operator"))
        print("listdir(local_operator):", names)
    except OSError as exc:
        print("listdir failed:", exc)
    if os.path.exists(cf):
        with open(cf, "rb") as f:
            raw = f.read()
        print("commands.json bytes:", len(raw))
        print("first 120 bytes:", raw[:120])

    # 診断では実入力を無効化してから Operator を作る
    config["dry_run"] = True
    op = Operator(config)
    print("processed_ids at startup:", sorted(op._processed_ids, key=str))
    cmds = op._read_commands()
    print("_read_commands() ->", cmds)
    print("=== probe done ===")


if __name__ == "__main__":
    main()
