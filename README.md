# Cluster-monitor

中文 | [English](#english)

## 中文

Cluster-monitor 是用于验证 **Edge-cluster** 模型的开源原型系统。Edge-cluster 是面向低成本边缘设备集群的高容错框架模型；Cluster-monitor 则实现了其中的核心控制路径，用于验证该模型在真实边缘任务中的可行性。

本项目不是论文的理论贡献本身，而是论文中用于验证模型的工程原型。

### 功能特性

- FastAPI 云端管理服务，支持 SQLite 持久化和简单 Web 页面。
- Python 边缘代理，支持心跳上报、LAN 节点发现、资源评分和任务执行控制。
- 支持首选节点任务分配，节点失效后可降级到备用节点。
- 支持可选的 FRP 转发配置更新。
- 支持可选的 FFmpeg RTSP-to-HLS 任务 worker，用于实时媒体处理类边缘任务验证。
- 支持 JSONL 实验日志记录和 CSV 结果分析。

### 目录结构

```text
app/                         FastAPI 云端管理服务
edge_agent/raspi_agent.py     边缘节点代理
experiment/                   实验日志分析脚本
examples/                     脱敏后的示例配置文件
paper_results/                论文实验结果 CSV
requirements-cloud.txt        云端服务依赖
requirements-edge.txt         边缘端可选传感器依赖
```

### 快速开始

启动云端管理服务：

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-cloud.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

浏览器访问：

```text
http://localhost:8000
```

配置边缘节点：

```bash
cp examples/raspi_agent_config.example.json edge_agent/raspi_agent_config.json
cp examples/cameras_config.example.json edge_agent/cameras_config.json
```

至少需要修改：

- `server.base_url`：云端管理服务地址。
- `device.device_id`：每个边缘节点必须不同。
- `cluster.site_id`：同一个局域网集群内保持一致。
- `cameras_config.json`：根据实际边缘任务或媒体任务修改。
- FRP 配置：仅在需要公网转发恢复时启用。

运行边缘代理：

```bash
cd edge_agent
python raspi_agent.py --once --print-payload
python raspi_agent.py
```

如需运行 RTSP-to-HLS 验证任务，需要在边缘设备安装 FFmpeg：

```bash
sudo apt update
sudo apt install -y ffmpeg
```

### 实验结果

`paper_results/` 包含论文实验使用的脱敏 CSV 文件：

- `experiment_summary.csv`
- `experiment_failover_windows.csv`
- `experiment_events_flat.csv`

这些文件记录了诱导节点故障、任务接管、超时后重分配、转发更新、worker 重启和运行开销等实验数据。为了避免泄露本地环境信息，结果文件中已删除本地日志路径。

重新分析实验日志：

```bash
python experiment/analyze_experiment_events.py logs/*.jsonl --output-dir experiment_results
```

标记一次故障实验：

```bash
python edge_agent/raspi_agent.py --mark-event failure_injected --mark-label trial-01-stop-node
```

### 典型应用场景

Cluster-monitor 已作为原型验证系统应用于一个制造业企业场景。该场景位于大型厂房环境，包含 30 多个实时媒体任务，并部署了 4 个低成本边缘节点，用于支持分布式任务执行和节点故障后的任务接管。该场景用于展示原型系统的典型应用价值；Edge-cluster 模型本身仍然保持任务无关。

### 安全说明

本仓库不包含真实部署配置、摄像头账号密码、FRP 凭据、数据库、抓拍图片、HLS 输出、模型权重或二进制运行文件。发布前仍建议再次检查是否包含私有 IP、密码、访问令牌、生产 URL 或设备专属信息。

当前原型主要验证模型核心控制路径。强一致性、节点认证、凭据加密、审计日志和大规模调度仍属于后续扩展方向。

## English

Cluster-monitor is an open-source prototype for validating the **Edge-cluster** model. Edge-cluster is a high-fault-tolerance framework model for low-cost edge device clusters, while Cluster-monitor implements the core control path used to validate the model with a real edge workload.

This project is not the theoretical contribution of the paper itself. It is the engineering prototype used for feasibility validation.

### Features

- FastAPI cloud manager with SQLite persistence and a simple web interface.
- Python edge agent for heartbeat reporting, LAN discovery, resource scoring, and task execution control.
- Preferred-node task assignment with backup-node degradation after node failure.
- Optional FRP forwarding update.
- Optional FFmpeg RTSP-to-HLS worker for real-time media-processing validation.
- JSONL experiment logging and CSV result analysis.

### Repository Layout

```text
app/                         FastAPI cloud manager
edge_agent/raspi_agent.py     Edge-side agent
experiment/                   Experiment log analysis script
examples/                     Sanitized example configuration files
paper_results/                CSV results used by the paper
requirements-cloud.txt        Cloud manager dependencies
requirements-edge.txt         Optional edge-side sensor dependencies
```

### Quick Start

Run the cloud manager:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-cloud.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open:

```text
http://localhost:8000
```

Configure an edge node:

```bash
cp examples/raspi_agent_config.example.json edge_agent/raspi_agent_config.json
cp examples/cameras_config.example.json edge_agent/cameras_config.json
```

Update at least:

- `server.base_url`: cloud manager URL.
- `device.device_id`: unique for each edge node.
- `cluster.site_id`: the same value for nodes in the same LAN cluster.
- `cameras_config.json`: replace with your own edge task or media task metadata.
- FRP settings: only required when public forwarding recovery is enabled.

Run the edge agent:

```bash
cd edge_agent
python raspi_agent.py --once --print-payload
python raspi_agent.py
```

For RTSP-to-HLS validation, install FFmpeg on the edge device:

```bash
sudo apt update
sudo apt install -y ffmpeg
```

### Experiment Results

The `paper_results/` directory contains sanitized CSV files used by the paper:

- `experiment_summary.csv`
- `experiment_failover_windows.csv`
- `experiment_events_flat.csv`

These files report induced node failures, task takeover, post-timeout reassignment, forwarding update, worker restart, and runtime overhead. Local log paths have been removed from the result files.

To re-analyze experiment logs:

```bash
python experiment/analyze_experiment_events.py logs/*.jsonl --output-dir experiment_results
```

To mark one failure trial:

```bash
python edge_agent/raspi_agent.py --mark-event failure_injected --mark-label trial-01-stop-node
```

### Typical Application Scenario

Cluster-monitor has been used as a prototype validation system in a manufacturing enterprise scenario. The deployment covered a large factory floor with more than 30 real-time media tasks and four low-cost edge nodes for distributed task execution and failure takeover. This scenario demonstrates a representative application of the prototype, while the Edge-cluster model remains task-agnostic.

### Security Notice

This repository does not include real deployment configuration, camera credentials, FRP credentials, databases, captured images, HLS outputs, model weights, or binary runtime files. Before publishing, check again for private IP addresses, passwords, access tokens, production URLs, or device-specific information.

The current prototype focuses on the core control path of the model. Strong consistency, node authentication, credential encryption, audit logging, and large-scale scheduling are future extensions.

## Citation

```text
Edge-cluster: A High-Fault-Tolerance Framework Model for Low-Cost Edge Device Clusters
```
