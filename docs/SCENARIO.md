# 历史街区工艺示范的驻点轮转表的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`suggest-next-craft-stop` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-craft-rotation` | `edition`、`accepted` |
| 2 | `publish-craft-rotation` | `edition`、`epoch` |
| 3 | `bind-demo-host` | `generation` |
| 4 | `ingest-demonstrator-checkin` | `recorded` |
| 5 | `bind-demo-host` | `generation` |
| 6 | `ingest-demonstrator-checkin` | `recorded` |
| 7 | `suggest-next-craft-stop` | `selected`、`epoch` |
| 8 | `record-demo-transfer` | `recorded`、`item` |
| 9 | `read-feedback-summary` | 业务成功 |
| 10 | `ingest-demonstrator-checkin` | `recorded` |
| 11 | `suggest-next-craft-stop` | `selected` |
| 12 | `bind-demo-host` | HTTP 409 |
| 13 | `read-decision-receipt` | 业务成功 |
| 14 | `sample-outcomes` | 业务成功 |
| 15 | `recheck-craft-stop` | `status`、`successor` |
| 16 | `recheck-craft-stop` | `reused` |
| 17 | `read-decision-receipt` | `recheck` |
| 18 | `recheck-craft-stop` | `status` |
