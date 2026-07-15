from __future__ import annotations

import sys


def main() -> int:
    try:
        from compressor.gui import run_app
    except ImportError as exc:
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "视频压缩助手无法启动",
                f"缺少运行依赖：{exc}\n\n请在项目目录运行：\npip install -r requirements.txt",
            )
            root.destroy()
        except Exception:
            pass
        return 1
    return run_app()


if __name__ == "__main__":
    sys.exit(main())
