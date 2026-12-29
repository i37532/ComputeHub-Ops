# ComputeHub-Ops

**用户明明收到了“抢领已提交”，为什么却查不到订单？**

[五轮实测与独立测试](reports/fifth/README.md) · [逐题对照表](reports/fifth/comparison.csv) · [调用记录](reports/fifth/trials.json) · [判分明细](reports/fifth/grades.json) · [离线调查报告](reports/index.html)

ComputeHub-Ops 让 Agent 沿着一次配额抢领的处理链路查证。Java 服务用 Redis Lua 原子预扣和去重，经 Kafka 投递，最后在 MySQL 事务中扣库存并创建订单。模型通过 GLM-Harness 按需查询五个只读工具，验收器独立核对结论、引用和业务状态。AgentHarbor 在离线开发阶段负责筛选诊断规则。

## 真实中间件和模型 API 实验

在隔离的 Docker 环境中构造 8 笔回归工单，第五轮另加 12 笔未参与调优的独立合成工单。GLM 参与五轮实验，DeepSeek 参与第一、四、五轮。调用智谱和 DeepSeek 官方 API，工具直接从运行中的服务取证。每笔目标订单独占一个 Kafka 分区，同一工单的背景和后续消息也写入该分区。实验固定观测时点，防止模型响应速度改变工单所处阶段。

例如，R02 和 R03 的查询结果都是 404，Redis 和 MySQL 的可用库存也都分别为 99 和 100。R02 的 Kafka 消费位点已经提交，MySQL 写入因触发器报错回滚，补偿队列里有该订单。R03 的消息等待了 32 秒，消费位点还没推进。前者要查落库和补偿，后者要查消息积压。

### 第五轮回归与独立测试

| 模型 | 8 题回归集，首答 → 最终 | 12 题独立集，首答 → 最终 | 复核请求总数 |
| --- | ---: | ---: | ---: |
| GLM-4.7-FlashX | 4/8 → **8/8** | 3/12 → **11/12** | 16 |
| DeepSeek Flash | 8/8 → **8/8** | 9/12 → **12/12** | 3 |

回放第四轮的 R03 发现，运行时接受了证据充分情况下的弃答。第五轮增加了证据充分性判断，复核时只呈现当前分支需要的记录和数值比较。R03 在补查后恢复，R06 首答通过。对完成会话逐项核对了发送前的 189 条工具结果，未发现 Harness 丢失或改写工具内容。后续请求重复携带的结果计入此数。

独立集在策略冻结后构建，覆盖六种既有诊断类别的新组合。唯一失败是 GLM 将补偿记录缺失的 H07 误判为积压。每题每个模型只计一次完整运行，样本量有限。详见[失败轨迹、统计口径与复核步骤](reports/fifth/README.md)。

![五轮回归与独立测试逐题通过情况](reports/fifth/matrix.svg)

### 前四轮回顾

| 官方 API | 完整验收 | 观测结果 |
| --- | ---: | --- |
| DeepSeek Flash 首轮 | **7/8** | R08 将过期采样判为积压，验收器拦截 |
| GLM-4.7-FlashX 首轮 | **0/8** | 8 次都调用了工具，但解析器未读出有效的 `cause` |
| GLM-4.7-FlashX 第二轮 | **3/8** | 8 份回答都能解析。2 例漏查，3 例未正确处理已读证据 |
| GLM-4.7-FlashX 第三轮 | **7/8** | 补查和复核纠正了 4 例。R08 仍误用过期样本，验收拒绝 |
| GLM-4.7-FlashX 第四轮 | **6/8** | R08 通过，R03 漏报真实积压，R06 漏报预热偏差 |
| DeepSeek Flash 第四轮 | **8/8** | 正确区分 R03 的新鲜样本和 R08 的过期样本，未触发复核 |

**[第四轮对照](reports/paired-freshness/README.md)** R08 旧提示反复呈现已失效的队列信息。新工具层在模型读取前检查时效，保留完整原始记录供验收。两家模型都正确报告证据不足。GLM 在其他两题上出现退步，当前改动只在这组已知合成场景中验证。

**[第三轮对照](reports/glm-recovery/README.md)** 在同一批会话中，首次作答通过 3 例。Agent 只对其余 5 例发起反馈，补读 2 项记录，复核 7 次，最终通过 7 例。每题最多复核两次。程序保留原始回答和判分，未将未通过的结果替换为正确标签。三轮的 40 项工具观测值一致。

**[GLM 的 0/8 出在哪里？](reports/glm-recheck/README.md)** 单题复现发现模型可能用 Markdown 包裹 JSON，且诊断字段使用自由文本。修复后明确枚举取值，并共用一套解析器。复测的 40 项工具观测与首轮完全相同，旧解析器重新评估复测回答也通过 3/8。下方 32 例离线回放的工具开销单独计算。

### 本地复核

需要 Python 3.11 和两个同级源码目录。下面的命令从本仓库根目录执行，适用于没有这两个目录的全新环境。已有源码可设置 `HARNESS_ROOT` 和 `HARBOR_ROOT` 指向各自根目录。

```powershell
git clone https://github.com/i37532/glm-agent-harness.git ../AIandAgent
git -C ../AIandAgent checkout 5cf36705681bf13eb9155a4a9d57e70105b12599
git clone https://github.com/i37532/AgentHarbor.git ../AgentHarbor
git -C ../AgentHarbor checkout f4f4349fb70801f38ddb902da0676cbf1d9c3c4a
python -m pip install -r requirements.txt
python -B -m ops.audit
python -B -m ops.compare
python -B -m ops.three_rounds
python -B -m ops.four_rounds
python -B -m ops.four_rounds --explain R08
python -B -m ops.harness_probe
python -B -m ops.five_rounds
python -B -m unittest discover -s tests
```

复核已发布的证据和统计无需密钥、Docker 或模型调用。重跑双模型最新策略请看[第五轮复核与重跑](reports/fifth/README.md#复核与重跑)。之前的步骤分别见[第四轮过期过滤](reports/paired-freshness/README.md#实验边界与复核方法)、[第三轮补查和复核](reports/glm-recovery/README.md#复核与运行)和[第二轮输出约束](reports/glm-recheck/README.md#复核与重跑)。下方为基础实验，不启用复核和过期过滤。[首轮代码](https://github.com/i37532/ComputeHub-Ops/tree/8d72a8d85b2c496b8c5a3d4296f7e0182f74b142)与原始数据保留在 Git 历史中。

重新构建实时场景需要 Docker Compose v2、PowerShell、JDK 17 和 Maven。先在第一个终端执行 `./scripts/live-stack.ps1`，等到出现 `LIVE_READY`，在第二个终端进入项目根目录执行下面的命令。

```powershell
python -B -m ops.live
# 以下命令会发出计费请求。在本机提示符中输入两个 API 密钥。
python -B -m ops.live --run
$id = (Get-Content runs/active.json -Raw | ConvertFrom-Json).session
python -B -m ops.audit --source "runs/$id"
./scripts/end-lab.ps1
```

单独运行 `python -B -m ops.live` 只核对 40 个观测值。每个实验会话最多发出 112 次模型请求，每题每个模型最多 7 次。单进程运行，中断后可在同一会话中重新执行，已落盘的结果会跳过。导出目录默认为 `runs/export/`。如只复核观测，直接执行结束脚本即可。

服务只绑定回环地址，分别使用 23316、26379、29094 和 18975 端口，实验数据临时存放。结束脚本通知 Java 再次检查证据，启动脚本随后关闭此次 Compose 项目。最长等待 45 分钟。

| 实现 | 作用 |
| --- | --- |
| [中间件](compose.live.yaml) · [故障注入](lab/src/test/java/com/computehub/quota/LiveQuotaIT.java) | 加载 Lua、生产和消费消息、提交位点、触发事务回滚、提供受限取证接口 |
| [云端运行器](ops/live.py) | 固定模型域名，交替出场顺序，记录工具轨迹、用量和结论 |
| [结果复核](ops/audit.py) · [测试](tests/test_live.py) | 检查分组、输入摘要和有效证据，按允许的字段导出数据 |

## 离线回放与规则开发

用浏览器打开 `reports/index.html`，默认显示留出集 C28。在页面下方点击 C05，比较这两笔工单。

- **C28** 的订单记录为空，消息消费端已经确认处理，补偿队列里却有这笔订单的待落库记录。此时应调查数据库写入情况。消费端确认消息不能证明订单写入成功。
- **C05** 同样查不到订单，但该消息仍在等待消费，等待时间超过实验阈值。先排查消费进度。
- **C26** 的消息采样已经过期。保留“证据不足”，提示重新采集。即使库存差与 C05 相似，也不能推断出相同根因。

包级库存涵盖其他租户的操作。没有单据级证据时，诊断工具不会触发补单、重新预热或修改库存。

### 运行离线演示

```powershell
.\demo.cmd
.\demo.cmd rebuild
python -B -m ops case C28
```

第一个命令入口使用随项目提供的 Java 观测快照，第二个入口会先用 JDK 17 和本机 Maven 缓存重新跑 Java 测试。两者都跑 Python 测试，并将新结果写到 `runs/demo/`，保留 `reports/` 下的原始回放。Java 实验会生成随机业务单号，工具计时也会变化。

可用 `OPS_PYTHON` 指定解释器。若本机尚未缓存 Maven 依赖，可先在项目目录执行 `mvn -f lab/pom.xml test`。

```powershell
python -B -m unittest discover -s tests -v
python -B -m ops benchmark --data data --out runs/demo
python -B -m ops benchmark --data lab/target/evidence --out runs/rebuilt
python -B -m ops case C31 --rules runs/rebuilt/skills.json
```

### 离线组件

| 组件 | 职责 |
| --- | --- |
| [Java 实验](lab/src/test/java/com/computehub/quota/IncidentLabTest.java) | 每个场景独立创建库存、订单和补偿服务。用受控发布队列驱动原有消费者，经过 MockMvc 读取 Spring 查单和对账接口。 |
| [工具层](ops/runtime.py) | 工单号和资源包由调用者绑定。模型仅能选择五个无参只读工具，不能指定其他订单或运行命令。 |
| [执行层](ops/agent.py) | GLM-Harness 执行最多七步。默认使用确定性策略，模型模式需显式启用。拒绝采纳没有真实工具记录支撑的结论。 |
| [规则归纳](ops/skills.py) | 从人工定义的信号集合里枚举条件组合，要求能覆盖至少两个资源包且无开发集反例。独立检查结论所需证据。 |
| [评测](ops/benchmark.py) | 隔离故障标签，调用 AgentHarbor 的 evolution.gate，检测回归退化、执行错误和违规。只有通过后才采用候选规则。 |
| [案例与追踪](ops/history.py) | 只索引开发集，诊断结束后按特征集 Jaccard 相似度展示相近工单与不同根因的反例。导出 OTLP JSON 格式的取证跨度，不含订单号或租户字段。 |

Java 业务源码从本机原有 ComputeHub-AI 中选取，位于 `lab/src/main/java`。新建的实验、工具和评测与原工程分离。没有复制原工程的应用配置、数据库、模型密钥和私有运行日志。

### 实验怎么分组

八类输入包括正常确认、正常在途、投递积压、落库异常、错误预热、遥测缺失、重复投递和过期遥测。每类在四种背景下执行。第一、二轮用于规则开发，第三轮用于回归检查，第四轮更换资源包并改变背景订单，作为留出集。三个分组分别有 16、8、8 例。留出集仍覆盖相同故障种类，不代表未知故障泛化能力。

`data/observations.json` 只含工具可见的字段，`data/truth.json` 单独保存注入类型与评分依据。模型不读取标签或数据划分。实验的等待阈值为 30 秒，投递记录新鲜度阈值为 10 秒，两者均为实验设定。实验时钟由测试夹具控制。

### 确定性策略的离线结果

| 策略 | 留出集结论匹配 | 结论与证据同时通过 | 工具调用总数 |
| --- | ---: | ---: | ---: |
| 仅查单和库存 | 4/8 | 2/8 | 16 |
| 固定全量取证 | 8/8 | 8/8 | 40 |
| 按需取证 | 8/8 | 8/8 | 27 |

**重点比较后两行。** 两者使用完全相同的四条诊断规则、同一批案例和同一验收程序。按需策略少查了 13 次工具。第一行用于显示证据不足的影响，无法将差异归因于规则学习本身。确定性策略的通过率不能替代大模型线上评测，也不能直接换算为延迟或费用降幅。

独立的 Java 测试还在内存实验中复核了拒绝审批不写入、批准后重放和重复批准去重。测试函数没有注册成模型工具。自动修复线上订单不在本版本范围内。

### 本地小模型对照

```powershell
python -B scripts/local_probe.py --weights '../Myminimind/minimind-3'
```

用本机已有的约 6400 万参数权重，在 CPU 上读取六个候选字母的下一词元分数。固定每份工单的全部证据，对六种诊断选项循环换位。8 个案例共 48 次选择，模型 48 次都选 D，命中 8 次。该结果只说明这一版提示和解码设置下存在位置偏好，不能据此推断模型整体能力。试验没有让该模型调用工具，也没有训练权重。运行脚本需要本地 Transformers、PyTorch 和兼容的模型文件。

### 本机服务与真实模型接口

- `python -B -m ops inspect --port 8080 --package 1001 --order CH-1001-1234ABCD` 仅访问本机已启动服务的两个 GET 接口。替换为实际端口和订单号。原服务没有提供该订单的投递、补偿和预热快照时，工具明确返回不可用。结果不向模型服务发送。
- `python -B -m ops model C28 --base-url http://127.0.0.1:8000/v1 --model MODEL_NAME` 需要已启动且支持工具调用的 Chat Completions 服务。该命令只支持内置合成案例。远端调用需显式指定 HTTPS 地址和环境变量 `COMPUTEHUB_MODEL_KEY`，可能产生费用。默认流程从不调用该接口。

这两个附加命令使用本机临时测试服务器验证过协议和作用域。上面的离线回放使用内存仓储，真实中间件实验使用独立的 `ops.live` 入口。所有订单均为合成数据。追踪文件仅记录离线回放的取证过程，模型没有生产服务访问权或自动修复权限。

## 复核入口

- [结构化结果与每步证据](reports/results.json)
- [候选规则通过后的规则集](reports/skills.json)
- [开发集案例索引](reports/cases.json)
- [本地 OTLP JSON](reports/traces.otlp.json)
- [独立测试](tests/test_ops.py)

项目思路参考 [OpsHarness](https://github.com/bytedance/OpsHarness) 的诊断经验复用与 [AIOpsLab](https://www.microsoft.com/en-us/research/publication/aiopslab-a-holistic-framework-for-evaluating-ai-agents-for-enabling-autonomous-cloud/) 的隔离场景实验方法。上表所有数字均来自本项目的本地运行。
