# NocelAIOS

**让人物今天的选择，真正改变明天的故事。**

NocelAIOS 面向起点中文网等平台的原创中文长篇。目标是从少量作者偏好和可选的一至五本获准参考作品出发，完成原创开书、滚动规划、正文创作、评审修订、长期连载和发行准备。

首期聚焦**都市生活、青春校园、娱乐明星、商战职场**。先从校园创业、生活喜剧、爱情和友情交织的男频都市重生方向验证。希望读者既想看主角能把事情办成什么样，也牵挂那些曾与他并肩的人。

## AI 负责创作，项目负责记住百万字

AI 主创负责选题、人物、规划、写作、查证、审读和修订。项目维护原文版本、人物状态、关系、知情、事件、伏笔和长线，让 AI 在每一章都取得正确的前文，并在改稿或中断后继续。真人优化定稿。

先建成长篇能力，用百万字测试材料检验，再创建小说并做章节测试。

**[从这里开始开发](AGENTS.md)** · [查看当前进度与任务表](docs/05-roadmap.md)

## 现在能运行什么

第一阶段的书稿库和最小测试台已可使用，需要 Python 3.11 以上，没有其他依赖。[实测结果](docs/results/2026-12-26-stage1.md)列出了通过的检查和仍缺的证据。

~~~sh
pip install -e ".[dev]"
pytest                              # 全部测试
nocelaios bench accept              # 逐项运行 T01～T20

export NOCELAIOS_DB=private/library.sqlite
nocelaios init
nocelaios save-text 书编号 场编号 第一章.txt --chapter 1 --activate
nocelaios compile 书编号 --scene 场编号 --viewpoint reader --goal "接着写下一场" --out private/out
nocelaios check 交接编号            # 改稿后判断旧交接还能不能用
nocelaios backup private/backup.sqlite
~~~

全部命令见 `nocelaios --help`，结果均为 JSON。书稿库不接受放在仓库内会被提交的位置。

## 设计资料

| 想了解什么 | 阅读位置 |
| --- | --- |
| 每一步由谁负责，依据是什么 | [00 AI 优先的分工总纲](docs/00-ai-first.md) |
| 产品边界与成功目标 | [01 产品目标](docs/01-product.md) |
| 如何选故事、写人物、决定是否改稿 | [02 创作与编辑](docs/02-creative-process.md) · [07 都市人物案例](docs/07-relationships.md) |
| 模块边界、技术选择和数据规则 | [03 技术架构](docs/03-architecture.md) |
| 怎样比较两代模型，决定保留或撤掉哪些步骤 | [04 质量实验与商业验证](docs/04-evaluation.md) |
| 百万字记忆、上下文、人物和长线怎样保证 | [08 长篇能力引擎](docs/08-long-form-engine.md) |
| 首个版本与知情样例 | [06 改稿后的下一场合作](docs/06-first-slice.md) |
| 都市作品研究的来源和局限 | [研究资料索引](docs/research/README.md) |

以上为项目目标与设计。可用功能和实测结果以任务表所列证据及实际仓库为准。公开仓库不存放私有书稿、读者记录和模型凭据。
