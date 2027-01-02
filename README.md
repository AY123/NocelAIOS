# NocelAIOS

**让人物今天的选择，真正改变明天的故事。**

NocelAIOS 面向起点中文网等平台的原创中文长篇。目标是从少量作者偏好和可选的一至五本获准参考作品出发，完成原创开书、滚动规划、正文创作、评审修订、长期连载和发行准备。

首期聚焦**都市生活、青春校园、娱乐明星、商战职场**。先从校园创业、生活喜剧、爱情和友情交织的男频都市重生方向验证。希望读者既想看主角能把事情办成什么样，也牵挂那些曾与他并肩的人。

## 从第一章到百万字

AI 主创选故事、塑造人物、安排场面并执笔，按需查原文、推演和审改。软件让正文与记忆一起生效，改掉一处旧约后，能找出哪些选择需要重新考虑。真人分批优化定稿。

前四阶段用现成片段和百万字测试材料检验记忆、改稿和恢复，也用已有材料检查模型能否读懂人物的弦外之音。第五阶段确认开书后，分别检验 AI 原稿、真人定稿和读者实际续读。第六阶段再看跨卷质量、百万字成书与真实订阅。

**[从这里开始开发](AGENTS.md)** · [查看当前进度与任务表](docs/05-roadmap.md)

## 现在能运行什么

书稿库、最小测试台、故事记忆、上下文、长线计划、Claude 套餐接入、创作执行、稿件核验、定稿与恢复已可使用，需要 Python 3.11 以上，没有其他依赖。实测结果分为[书稿库与测试台](docs/results/2026-12-26-stage1.md)、[故事记忆](docs/results/2026-12-26-story-memory.md)、[上下文](docs/results/2026-12-26-context.md)、[长线](docs/results/2026-12-27-longline.md)、[Claude 套餐接入](docs/results/2026-12-27-claude-plan.md)、[创作执行](docs/results/2026-12-27-writing.md)、[稿件核验](docs/results/2026-12-27-vetting.md)和[定稿与恢复](docs/results/2026-12-27-commit.md)，另有[创作执行和提取](docs/results/2027-01-02-real-trial.md)、[稿件核验](docs/results/2027-01-02-vetting-trial.md)的首次真实检验，列出了通过的检查和仍缺的证据。创作执行和稿件核验只用真实模型做过小规模检验，改稿后的 AI 查漏还没有。AI 提取已在公版短篇上达到目标，尚未在当代网文和长篇上检验。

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

故事记忆由两个互不知情的 AI 各提取一遍，程序核对出处和差异，再推算任意时点的状态。候选变化不会改动书稿。

~~~sh
nocelaios memory brief 书编号 --scene 场编号 --out private/in      # 编制提取材料
nocelaios memory submit 材料编号 回件.txt --role extract --model 模型 --run 运行编号
nocelaios memory submit 材料编号 查漏.txt --role audit --model 模型 --run 另一次运行
nocelaios memory assess 提取回件 --audit 查漏回件                  # 列出接受、待核和拒绝
nocelaios memory register 提取回件 --audit 查漏回件                # 登记候选变化
nocelaios memory state 书编号 --through 场编号                     # 推算该场结束时的状态
~~~

动笔前编制上下文。必需的旧事、人物现状和到期事项一条不少才会交出，放不下就拒发并列出原因。请求的写法见 [08](docs/08-long-form-engine.md#怎样编制与补查)。

~~~sh
nocelaios context build 请求.json --out private/context            # 编成的写出 context.md
nocelaios context search 上下文编号 "雨伞|伞" 林岑                 # 补查原文，计入用量
nocelaios context open 上下文编号 c12/p3                           # 打开一处原文
nocelaios context check 上下文编号                                 # 改稿后判断还能不能用
nocelaios context delivered 上下文编号 发出的全文.txt              # 核对必需项有没有漏送
~~~

计划分版保存，只改未来。每写完一章检查一次，看哪些线到期、逾期、依据变了或局面重复。写法见 [08](docs/08-long-form-engine.md#计划怎样保存和检查)。

~~~sh
nocelaios plan brief 书编号 --out private/plan                     # 现行计划、提醒、没了结的事和写法
nocelaios plan propose 改动.json                                   # 保存一版并检查，不会自动选用
nocelaios plan choose 计划编号 --by 谁选定的                       # 选定后自动带进写作材料
nocelaios plan remind 书编号                                       # 逐章检查
nocelaios plan trace 计划编号 长线编号                             # 一条线的历次改动和理由
~~~

提取、规划和作答可以直接交给 Claude，用的是自己的 Claude 套餐，不需要接口密钥。先在这台电脑上装好官方的 Claude Code 并用套餐登录（`claude auth login`），再登记用量上限。没有登记上限时一次也不会调用。终端找不到 `claude` 命令时，把环境变量 `NOCELAIOS_CLAUDE` 设为它的完整路径。规则见 [03](docs/03-architecture.md#怎样用套餐调用-claude)。

~~~sh
nocelaios run account                                              # 核对登录和套餐余量，不消耗用量
nocelaios run limit --tokens 200000 --calls 5 --by 授权人 --words "原话"
nocelaios run ping                                                 # 只发一句话，核对能否接通
nocelaios run memory 书编号 --scene 场编号                         # 提取、查漏、按需复核并登记
nocelaios run plan 书编号                                          # 提出一版计划并检查，不会自动选用
nocelaios run context 上下文编号 --out private/answers             # 发出编好的材料，取回文字
nocelaios run model 书编号 extract --model 完整型号 --by 谁决定的  # 只换这本书的这个用途
nocelaios run usage 书编号                                         # 各用途的次数、结果和实际用量
~~~

写一场时，主创可以查原文、请人物推演、改稿，再从几稿里盲选一稿。选定的稿子不会自动生效。写法见 [08](docs/08-long-form-engine.md#怎样执笔和选稿)。

~~~sh
nocelaios write start 上下文编号 --scene 场编号                    # 开始一项创作
nocelaios write brief 创作编号 --out private/write                 # 看下一步会发出什么，不消耗用量
nocelaios run write 创作编号                                       # 做到选定一稿，或说明缺什么
nocelaios write note 创作编号 要求.txt --role author --by 提出者   # 作者提要求，接着写
nocelaios write show 创作编号                                      # 进度、各稿来历和下一步
nocelaios write text 创作编号 --out private/write                  # 写出各稿文字
nocelaios write choose 创作编号 d1 --by 谁选定的 --why 理由        # 真人直接选定
~~~

选定以后先核验，才能作为后文的依据。程序查账目、归属、承诺和知情来源，AI 另开上下文通读再复核。通过也不会自动生效。写法见 [08](docs/08-long-form-engine.md#怎样核验候选稿)。

~~~sh
nocelaios run vet 创作编号                                         # 做到通过，或停在待核
nocelaios run vet 创作编号 --fix 2                                 # 没解决的发现最多交回主创两次
nocelaios vet show 核验编号                                        # 各处发现、复核理由和下一步
nocelaios vet answer 核验编号 f1 --at c12/p3 --by 谁 --why 说明     # 补上前文出处，再复核一次
nocelaios vet rule 核验编号 f1 --by 谁裁决的 --why 理由            # 真人裁决不成问题
nocelaios vet check 核验编号                                       # 能不能放行
nocelaios run read 创作编号                                        # 文学盲读，默认只留底，不影响任何一步
~~~

核验通过后提交，整章一起生效。改掉前面一处，用得上它的后文先暂停，逐项复核或改稿后再用。写法见 [08](docs/08-long-form-engine.md#怎样生效定稿和改稿)。

~~~sh
nocelaios commit takeover 书编号 --by 谁 --why 理由                # 接管直接导入的正文，每本书一次
nocelaios commit preview 核验编号                                  # 先看改了什么、哪些后文会暂停，不写入
nocelaios commit accept 核验编号 --by 谁                           # 成为暂定稿，后文可以用了
nocelaios commit status 书编号                                     # 各场的状态，等着复核的场和原因
nocelaios run impact 书编号 提交编号                               # 请 AI 另查没有登记到的牵连
nocelaios commit keep 书编号 场编号 --by 谁 --why 理由 --evidence "c12/p3 原句"   # 复核后照旧
nocelaios commit revise 书编号 场编号 改过的.txt --by 谁          # 真人改过的字，核验以后再提交
nocelaios commit withdraw 书编号 提交编号 --by 谁 --why 理由       # 撤回一次提交
nocelaios commit sheet 书编号 --chapters 1-20 --out private/read   # 写出原文和确认单
nocelaios commit confirm 书编号 private/read/confirm.json --by 谁  # 真人读过后成批定稿
~~~

停下时会说明原因，退出码为 4。处理后重跑同一条命令，会从停下的地方接着做，已完成的不再消耗用量。

全部命令见 `nocelaios --help`，结果均为 JSON。书稿库不接受放在仓库内会被提交的位置。

## 设计资料

| 想了解什么 | 阅读位置 |
| --- | --- |
| 每一步由谁负责，依据是什么 | [00 AI 优先的分工总纲](docs/00-ai-first.md) |
| 产品边界与成功目标 | [01 产品目标](docs/01-product.md) |
| 如何选故事、写人物、决定是否改稿 | [02 创作与编辑](docs/02-creative-process.md) · [07 都市人物案例](docs/07-relationships.md) |
| 模块边界、技术选择和数据规则 | [03 技术架构](docs/03-architecture.md) |
| 怎样验收人物、情节、追读、模型升级和长篇可靠性 | [04 质量实验与商业验证](docs/04-evaluation.md) |
| 百万字记忆、上下文、人物和长线怎样保证 | [08 长篇能力引擎](docs/08-long-form-engine.md) |
| 第一项离线任务的版本与知情样例 | [06 改稿后的下一场合作](docs/06-first-slice.md) |
| 都市作品研究的来源和局限 | [研究资料索引](docs/research/README.md) |

以上为项目目标与设计。可用功能和实测结果以任务表所列证据及实际仓库为准。公开仓库不存放私有书稿、读者记录和模型凭据。
