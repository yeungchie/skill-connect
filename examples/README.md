# 示例

以下脚本面向已经完成服务端安装与客户端配置的环境，均从 `skill_connect` 顶层导入公开 API；
可通过 `python examples/<name>.py --help` 查看参数。

- `headless_gui_cdslib.py`：在隔离工作目录写一份 `cds.lib`（`INCLUDE` 原工程 `cds.lib`），
  再启动 `headless_gui`，让 PDK 与工程库在隔离 `cwd` 中可见。
- `modal_form.py`：后台执行会弹出模态表单的 SKILL 表达式，通过 X11 侧路等待、查看并执行
  显式动作，最后等待原请求的结果。动作必须由调用方明确选择（`--key` / `--click` /
  `--close`），不对未知弹窗做自动猜测或自动重试。
- `reuse_session.py`：复用已有运行中的 Virtuoso 会话；找不到时可用 `--start-gui` 启动一个
  `headless_gui` 实例并在多次执行之间复用。不创建常驻守护进程或显示池。
