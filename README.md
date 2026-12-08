# MetaDrive 安全场景平台

[中文](README.md) | [English](README_EN.md)

本项目是在本人[原本科毕业设计项目](https://gitee.com/liu-shengdong-714/Intelligent-driving-scenario)基础上开展的改进型项目。它延续智能驾驶场景生成与安全管理的研究目标，以 MetaDrive 原生场景为基础，设计可复现的安全场景生成、仿真评测和证据管理平台。

## 项目目标

平台围绕“安全需求 → 参数化场景 → MetaDrive 仿真 → 安全判定 → 证据追溯”建立完整流程。研究人员和测试人员可以将安全需求关联到场景版本与运行结果，查看碰撞、最小碰撞时间等指标，并追溯判定依据。风险模型使用平台产生的真实仿真数据训练，在有限运行预算内辅助选择值得测试的场景。

## 设计范围

- 使用 MetaDrive 作为唯一仿真执行器。每个场景版本同时保存可编辑的参数规格和可由 `ScenarioEnv` 重载的原生场景数据集。
- 支持前车切入、前车紧急制动和变道三类参数化场景；通过版本化注册接口扩展其他场景类别。
- 管理安全需求、场景、运行证据与安全标记，并提供双向追溯和变更后的复验提示。
- 单场景运行展示 MetaDrive 的实时俯视画面；批量实验以无画面方式运行。
- 基于真实仿真结果训练风险模型，比较模型引导选择与同预算随机选择。第二阶段计划增加自然语言入口，仅将描述映射为已支持模板的参数配置。

## 技术架构

后端采用 Python 3.11、FastAPI 和 SQLite，独立 worker 运行 MetaDrive 仿真任务；前端采用 Vue 3 和 TypeScript。场景规格、原生数据集、运行轨迹、指标及模型版本共同构成可复验的证据链。目标运行环境为 macOS arm64。

## 本地启动

本地人工审核可在项目根目录用一个终端启动全部服务：

```sh
scripts/start-local.sh
```

网页地址为 `http://127.0.0.1:5173/`，API 文档为 `http://127.0.0.1:8000/docs`。按 Ctrl+C 统一停止；日志保存在 `var/logs/`。脚本使用已有的 `var/` 数据，首次缺少前端依赖时会运行 `npm ci`。如需更换端口，可设置 `SAFETY_LOCAL_API_PORT` 和 `SAFETY_LOCAL_WEB_PORT`。

也可以在项目根目录打开两个终端，分别启动 API 和仿真 worker。

```sh
UV_CACHE_DIR="$PWD/.cache/uv" uv run --locked safety-platform serve
```

```sh
UV_CACHE_DIR="$PWD/.cache/uv" uv run --locked safety-platform worker
```

访问 [API 文档](http://127.0.0.1:8000/docs) 查看请求格式。两个进程默认共享 `var/`。如需更换目录，请为两者设置相同的 `SAFETY_PLATFORM_VAR`，也可用 `SAFETY_PLATFORM_DB` 单独指定 SQLite 文件。

- 向 `POST /api/runs` 提交 `scenario_version_id`。可视化运行附带 `"visualize": true`，随后用运行 ID 查询状态，并通过 `/api/runs/{id}/frames` 订阅二进制 JPEG。末帧默认保留 60 秒。
- 场景版本可导出为 ZIP。Web 重建导入使用 `POST /api/scenarios/import`，请求体为 ZIP 原始字节，类型为 `application/zip`。
- 将可信导出包解压到独立目录后，使用 `uv run --locked safety-platform run-bundle <目录>` 回放，或使用 `uv run --locked safety-platform import-bundle <目录>` 登记为新的场景版本。
- 有足够的有效运行后，向 `POST /api/models/train` 提交 `training_run_ids`（本次训练允许使用的有效运行 ID）、`frozen_scenario_ids`（预先固定且已完成有效运行的场景 ID）、`seed` 和可选的 `max_iter_candidates`。随机对照组运行不得放入 `training_run_ids`。worker 异步训练；用返回的 ID 查询 `GET /api/models/{id}`，查看状态、验证指标、覆盖范围和模型摘要。只有在同一参数模式拥有至少两个训练组、一个验证组和一个冻结测试组时才提供风险预测。冻结测试指标留待最终实验报告。

## 启动网页

API 和 worker 启动后，在第三个终端运行以下命令。

```sh
npm --prefix web ci
npm --prefix web run dev
```

打开 `http://127.0.0.1:5173/`，从「安全需求」创建需求，再生成关联场景并启动「可视化运行」。页面会显示 MetaDrive 实时俯视画面，运行结束后可查看 TTC、二维轨迹和安全标记。开发服务器会将 HTTP 与 WebSocket 请求转发到本机 API。若 API 使用其他端口，以 `SAFETY_API_ORIGIN=http://127.0.0.1:<端口>` 启动前端。

## 设计文档

- [第一版验收记录](docs/第一版验收记录.md)
- [需求追溯矩阵](docs/需求追溯矩阵.md)
- [部署说明](docs/部署说明.md)
- [同预算实验方案和结果](docs/实验方案.md)
- [需求基线与设计草案](docs/需求基线与设计草案.md)
- [项目实施计划](docs/项目实施计划.md)
- [仿真器兼容性验证](docs/仿真器兼容性验证.md)
- [功能可行性评估](docs/功能可行性评估.md)
- [页面烟测记录](docs/页面烟测记录.md)
- [风险模型卡模板](docs/风险模型卡模板.md)
- [相似开源项目调研](docs/相似开源项目调研.md)
