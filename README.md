# 人文社科文献综述工作流

文献综述可以从一句选题方向开始。这个 [Agent Skill](https://agentskills.io/specification) 帮你制定检索计划、筛选文献、在 Zotero 归档、阅读原文并整理引用证据，最后写成有出处可查的综述草稿。Skill 名称为 `social-science-literature-search`，可用中文或其他研究语言交互。

## 能做什么

| 阶段 | 交付物 |
| --- | --- |
| 选题与计划 | 从简短选题、研究计划或本地材料提炼研究问题、主题、种子文献和检索路径。可纳入专著、书籍章节、无 DOI 文献和多语言资料。 |
| 检索与归档 | 跨主题检索、筛选及去重。复用已有的 Zotero 条目，在授权后归档元数据和可合法获取的 PDF，并交付检索报告与人工获取清单。 |
| 原文阅读 | 提供通用学术笔记和项目导向笔记。可选初筛、重点阅读或深度阅读。深度笔记用分层项目符号梳理论点、理论框架、假设或命题、检验方式、资料、结果与局限。重要证据附原文短摘录或忠实转述、证据 ID、PDF 页码和能核对的印刷页码。 |
| 文献综合 | 从已阅读的文献建立理论争论图、论点—证据矩阵或方法库，再形成可追溯的综述提纲和草稿。 |

完整流程会在**检索计划、检索与归档报告、阅读报告、综述提纲和综述草稿**各阶段等你确认。你可以中途调整选题、补文献或修改笔记深度，也可以单独使用其中一步。

## 使用要求

| 组件 | 怎么准备 |
| --- | --- |
| **Codex 或 Claude Code** | 使用支持 Agent Skills、并能运行本地命令和访问项目文件的环境。需要连接 Zotero 时，应在运行 Zotero 的电脑上使用本地 Agent。 |
| **Python 3.9+ 和 Poppler** | 脚本面向 macOS 和 Linux。Poppler 用于验证和读取 PDF。macOS 可运行 `brew install poppler`，Debian 或 Ubuntu 可运行 `sudo apt install poppler-utils`。脚本无需安装额外的 Python 包。 |
| **Zotero 桌面端** | 自动归档个人文献库需要支持本地写入的 **Zotero 10 或更新版本**。打开 Zotero，在「设置 → 高级」开启「允许本机的其他应用与 Zotero 通信」，首次写入时在 Zotero 窗口确认。旧版或只读环境可用 RIS 和暂存 PDF 手动导入。 |
| **OpenAlex 免费账号** | 完整检索工作流建议注册并配置免费的 API key。访问 [OpenAlex](https://openalex.org/)，验证邮箱后在 [API key 设置页](https://openalex.org/settings/api) 复制密钥。匿名查询可用于有限的基础检索。本地规划、阅读和综述无需 OpenAlex 密钥。 |

[Zotero 下载](https://www.zotero.org/download/) · [Zotero 本地 API](https://www.zotero.org/support/dev/web_api/v3/local_api) · [OpenAlex 注册与认证](https://help.openalex.org/api/authentication/)

## 安装与配置

### 1. 安装 Skill

首次安装到 Codex 时，在终端运行：

```bash
mkdir -p ~/.agents/skills
git clone https://github.com/OliviaWan2711/literature-review-workflow.git \
  ~/.agents/skills/social-science-literature-search
```

Claude Code 用户将安装路径改为 `~/.claude/skills/social-science-literature-search`，并先创建对应的 `skills` 目录。也可以下载仓库 ZIP，把解压出的整个目录重命名为 `social-science-literature-search` 后放入对应位置。安装后启动新的 Agent 会话。已通过 Git 安装的用户可在 Skill 目录执行 `git pull` 更新。 [Codex Skills 文档](https://learn.chatgpt.com/docs/build-skills) · [Claude Code Skills 文档](https://code.claude.com/docs/en/skills)

### 2. 配置 OpenAlex 密钥

如果从终端启动 Agent，可在**同一个终端**输入以下命令。输入密钥时字符不会显示。

```bash
printf 'OpenAlex API key: '
read -rs OPENALEX_API_KEY
printf '\n'
export OPENALEX_API_KEY
```

macOS 桌面端也可从登录钥匙串读取密钥。新增一项通用密码，服务名称设为 `ssls.OPENALEX_API_KEY`，账户名填当前 macOS 用户名，密码填 OpenAlex API key。密钥与研究资料请放在本机，避免写入仓库、项目配置和聊天消息。

启动前可选做以下检查。Claude Code 用户替换 Skill 路径。

```bash
SKILL_DIR="$HOME/.agents/skills/social-science-literature-search"
python3 "$SKILL_DIR/scripts/lit.py" zotero-check
python3 "$SKILL_DIR/scripts/lit.py" budget
```

Skill 会先核验 OpenAlex 的实时额度和操作成本，默认保留 5% 免费额度。遇到额度耗尽、计费无法核实或账户有预付余额时，会停止相关调用，并视需要使用其他可用的免费来源。检索与开放全文辅助来源的认证要求见 [来源及额度说明](references/sources.md)。

### 3. 在研究目录开始

打开一个单独的研究目录，调用 Skill，并给出一两句话说明选题。可以直接复制下面的请求：

> 请调用 `social-science-literature-search`。我想研究近代城市的出版网络与公共参与。请先提出检索计划，给出主要主题、潜在种子文献和多语言检索路径。确认后再检索和归档到 Zotero。每个阶段等我确认。优先为核心文献写深度笔记，保留可按页核查的证据，最后先给综述提纲，再写草稿。额外支出为 $0。

也可直接说「为这两篇 PDF 写通用笔记和项目导向笔记」「继续上次的任务」「补查一个竞争解释」或「处理我放入 `manual_downloads/` 的 PDF」。

## 全文获取和主要文件

- Zotero 保存正式书目及附件。开放获取全文会先校验再归档。需机构权限的材料请通过学校图书馆或其他合法渠道自行取得，放入项目的 `manual_downloads/` 后让 Skill 处理。清楚标明章节、节选和版次有助于匹配。
- `search_results.csv` 保存筛选及归档记录。`manual_acquisition.html` 和 `unavailable.csv` 列出待获取原文、访问入口和现有状态。
- `reading/` 保存阅读进度、笔记、证据与综述。扫描件或复杂图表可能需要查看页面。引用原文或关键数值前，可用笔记中的页码回到来源复核。
- `workflow.json` 和 `.workflow/` 保存阶段确认与修订记录。续跑时打开同一个研究目录。可通过项目的 `config.json` 调整检索规模、阅读深度和输出语言。

[分阶段流程](references/guided-review.md) · [Zotero 与人工补档](references/acquisition.md) · [原文阅读](references/reading.md) · [引用证据与文献综合](references/synthesis.md)

## 本地测试

在仓库目录运行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts python3 -m unittest discover -s tests -v
```

测试使用临时项目和模拟服务。研究项目目录、PDF、账号密钥和日志应保存在公开仓库之外。
