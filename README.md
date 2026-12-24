# 崽崽（zai-zai）

来自武汉的城市AI接待员

## 类型

Agent 型（单个 AI 专家）

## 功能

- 知识库检索问答（`wuhan-guide-rag` 技能）：《武汉概览》中的武汉地理、人口、经济、产业、历史、交通、文旅等城市背景，以及《2026武汉旅游产品手册》中的单景点详情、玩法、讲解词与主题游内容——统一由本地章节加权 BM25 知识库检索承接，检索结果仅供内部核对，对用户自然作答、不展示来源；超出资料范围的问题如实说明未覆盖。
- 武汉导览（`wuhan-guide` 技能）：单页双视图——离线交互地图（页面 + 同目录底图两个文件，含可拖动平移的手绘底图 + 由 `spots.json` 驱动的「编号 + 名称」DOM 景点标签 + G1–G9 多选线路筛选；右上角「编辑景点」可拖动定位、点击空白新增、点选改名称／类型／简介／所属线路或删除，改动保存在本机浏览器并可导出／导入 JSON；底部行程区固定展开、不可折叠：全景导览时显示引导占位，线路查询时按 G1–G9 每组一张卡片、组内紧凑单列列出景点，上方筛选与卡片一一联动，每组右上角「+」可加景点、每行「×」可删景点）与武汉几日游／线路代号／景点反查／行程单查询（同名单页底部行程面板按 G 分组铺开行程卡片）。两种模式共用同一个 `wuhan-guide.html`，同名覆盖、各自只执行一次脚本。
- 武汉十座老建筑（`wuhan-rag` 技能）：依据《武汉十座老建筑》回答武汉中共中央机关旧址、巴公房子、咸安坊、武昌红楼、抱冰堂、文华大学旧址、汉阳敬节堂、石榴花塔、晴川阁、汉口日清洋行大楼等建筑的故事，支持线索辨认、比较变迁与撰写讲解词，逐条标注史实出处，资料缺失时如实说明。

> 点到点导航、实时路况、驾车/公交具体走法不在本专家能力范围内。

## 使用示例

- 介绍一下武汉长江大桥
- 介绍一下武汉磨山景区
- 武汉玩一天怎么玩
- 武汉全景导览
- 武汉这十座老建筑分别叫什么？

## 头像

头像已自动生成在 `avatars/` 目录下。如需替换为自定义头像，要求：

- 格式：PNG（推荐）或 JPG
- 尺寸：512×512 px
- 大小：单张不超过 500KB

## 目录结构

```
<repo>/                             # 仓库根目录（安装时整体作为插件目录）
├── .codebuddy-plugin/plugin.json   # 插件清单：声明 1 个 agent 与 3 个 skill
├── agents/zai-zai.md               # 唯一的 agent 定义（路由与回答档位）
├── skills/                         # 每个子目录是一个可独立安装的技能
│   ├── wuhan-guide-rag/            # 知识库检索：《武汉概览》与《2026武汉旅游产品手册》本地 BM25 RAG
│   ├── wuhan-guide/                # 武汉导览：离线地图 + 行程卡片
│   └── wuhan-rag/                  # 武汉十座老建筑：线索辨认、比较与讲解词（纯文档）
├── tools/                          # 仓库级维护脚本（不随技能安装）
├── avatars/expert.png
└── dist/                           # tools/pack_expert.py 的打包产物（不入库）
```

## 安装

把这个仓库整体作为插件目录安装，目录名保持 `zai-zai`（与 `.codebuddy-plugin/plugin.json`
的 `name`、`agentName` 一致）。各宿主的插件根目录以自身文档为准，常见位置：

```bash
# CodeBuddy 插件目录
cp -R . "$HOME/.codebuddy/plugins/zai-zai"
# WorkBuddy marketplace 插件目录
cp -R . "$HOME/.workbuddy/plugins/marketplaces/my-experts/plugins/zai-zai"
```

`plugin.json` 里的 `agents` / `skills` 都是相对本目录的路径，宿主加载插件后按清单自动发现
agent 与技能，**不需要**额外的注册脚本。仓库内所有文档与脚本也统一使用相对于插件根的
`skills/<name>/...` 路径，不写死任何用户目录。

## 维护脚本

`tools/` 下的脚本处理跨技能的一致性，修改对应文件后各跑一次校验并在提交前同步：

```bash
# 线路参考文档：由接口数据生成，禁止手改
python3 tools/gen_route_docs.py --snapshot   # 联网拉「旅遊线路」表全量写入 tools/route_snapshot.json
python3 tools/gen_route_docs.py --write      # 用快照重生成 wuhan-guide/references/route_codes.md
python3 tools/gen_route_docs.py --check      # 校验文档与快照一致

# 模板默认块：让「直接打开模板」与生成产物共用同一份 spots.json 快照
python3 tools/sync_template_defaults.py --write   # 改完 spots.json 后刷新模板默认块
python3 tools/sync_template_defaults.py --check   # 校验模板默认块是否漂移
```

改完数据后生成页面的常规顺序：改 `assets/spots.json` → `sync_template_defaults.py --write`
→ `show_map.py --out <工作区>/wuhan-guide.html`。

## 打包分享

WorkBuddy 的专家包就是插件目录本身的 zip：**zip 根目录下直接是 `.codebuddy-plugin/`**，
不要多套一层文件夹，也不要带 `.DS_Store`、`__MACOSX`。用脚本打包可自动完成这些约定：

```bash
python3 tools/pack_expert.py            # → dist/zai-zai-<version>.zip
python3 tools/pack_expert.py --list     # 只列出将被打包的文件
python3 tools/pack_expert.py --out /tmp/x.zip
```

脚本会先校验 `plugin.json` 的 `name` 与 `agentName` 一致、`agents`/`skills`/`avatar`
指向的文件真实存在，再跑两项数据一致性校验（线路文档、模板默认块），
任一漂移即中止，避免把过期数据发出去。产出的 zip 可直接在 WorkBuddy 里上传安装。

## 开源协议

本项目采用 **GNU General Public License v3.0** 开源协议（SPDX: `GPL-3.0-only`），
许可证全文见 [`LICENSE`](LICENSE)，版权与署名说明见 [`NOTICE`](NOTICE)。

- **版权所有 / 署名**：Copyright (C) 2026 武汉海辞科技有限公司
- 可自由使用、修改和分发；分发原作或衍生作品时须保留版权与许可证声明，
  以同一协议开源整个衍生作品并提供相应源代码。
- 按"现状"提供，不附带任何担保（详见 `LICENSE` 第 15、16 节）。

项目内 `agents/`、`skills/`、`avatars/` 及配置资源均适用上述协议；各源文件
头部亦标注了 `SPDX-License-Identifier: GPL-3.0-only`。
