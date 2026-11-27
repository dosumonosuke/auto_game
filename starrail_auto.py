# -*- coding: utf-8 -*-
"""後方互換ラッパー：スターレイル用として engine.py を呼ぶ。
v0.2 からは launcher.py から自動化を選ぶのが標準。"""
import sys

import engine

if __name__ == "__main__":
    if "--dir" not in sys.argv:
        sys.argv += ["--dir", "automations/starrail_daily"]
    sys.exit(engine.main())
