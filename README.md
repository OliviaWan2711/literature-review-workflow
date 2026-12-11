# 人文社科文献综述工作流

把一句选题、一份研究构想或已有书目，变成一套能继续使用的 Zotero 文献库、可回原文的阅读笔记，以及有出处的综述提纲和草稿。可用中文或其他研究语言交互。Skill 名称为 `social-science-literature-search`。

[K-Dense Scientific Agent Skills](https://github.com/K-Dense-AI/scientific-agent-skills) 提供跨学科科研工具库，[literature-research](https://github.com/itachwww/literature-research) 强调可复现的检索、筛选、合法全文获取和导出。本项目适合想让**同一个人文社科选题在 Zotero 里持续推进**的人。它先形成可讨论的文献地图，再把各主题的发现、藏书与附件、原文页码、研究设计和综述论证接起来。各阶段可停下来确认，也能在改题后保留旧记录并补查。

## 在 Codex 里开始

在能访问你电脑文件的 Codex 本地会话中，直接发送：

> 请用 `$skill-installer` 安装 https://github.com/OliviaWan2711/literature-review-workflow 。Skill 在仓库根目录，安装名是 `social-science-literature-search`。安装后检查本机 Python、Poppler、Zotero 和 OpenAlex 的配置，告诉我需要配合哪一步。

系统如提示联网、写入 Skill 目录或安装依赖，确认对应操作即可。安装后开一个新会话。已有旧版时，可以让 Codex 先检查安装位置并保留你的本地改动，再升级。 [Codex Skill 安装器](https://github.com/openai/skills/tree/main/skills/.system/skill-installer)

### 首次配置，你需要做什么

| 项目 | 你需要做什么 | Skill 会怎么协助 |
| --- | --- | --- |
| **Zotero 桌面端** | 要自动归档时，安装并打开 **Zotero 10+**。在「设置 → 高级」开启「允许本机的其他应用与 Zotero 通信」，首次写入时在 Zotero 窗口授权。 | 检查本地连接和写入能力。当前使用个人库，旧版或只读环境可交付 RIS 和待附 PDF。 |
| **OpenAlex 免费账号** | 要做完整检索时，到 [OpenAlex](https://openalex.org/) 免费注册、验证邮箱，在 [设置页](https://openalex.org/settings/api) 复制 API key。可以直接对 Codex 说「请帮我配置 OpenAlex 密钥」。 | macOS 上可弹出本机隐藏输入框，把密钥保存到用户私有配置，再核验免费额度。请在弹窗里粘贴，避免把密钥发到对话中。已有环境变量或钥匙串配置可直接复用。匿名基础检索额度较低，规划、读本地 PDF 和综合已有笔记无需 OpenAlex 密钥。 |
| **Python 3.9+ 和 Poppler** | 通常先让 Codex 检查。若已有工具，直接使用。只有缺失时才需要安装或同意安装。 | 检查系统和 Codex 环境中可用的工具。Poppler 用于校验和读取 PDF。有些 Codex 本地环境已提供它，例如本项目之前的测试环境。缺失时，Agent 会根据系统提供安装指引，或在获得必要权限后代为安装。 |

自动检索使用额外付费为 $0 的策略。OpenAlex 调用前核验实时额度和操作成本，默认保留 5% 免费额度。额度或计费不明确时暂停相关请求。 [Zotero 下载](https://www.zotero.org/download/) · [Zotero 本地 API](https://www.zotero.org/support/dev/web_api/v3/local_api) · [OpenAlex 认证](https://help.openalex.org/api/authentication/) · [来源与限额](references/sources.md)

<details>
<summary>备用方式：手动安装、排查或从终端配置</summary>

可下载仓库 ZIP，把解压目录改名为 `social-science-literature-search`，移入 `~/.agents/skills/`（Codex）或 `~/.claude/skills/`（Claude Code）。也可以克隆：

```bash
mkdir -p ~/.agents/skills
git clone https://github.com/OliviaWan2711/literature-review-workflow.git \
  ~/.agents/skills/social-science-literature-search
```

Python 3.9+ 和 Poppler 是本地脚本所需。macOS 若已安装 Homebrew，可用 `brew install python poppler`。Debian 或 Ubuntu 可用 `sudo apt install python3 poppler-utils`。平台安装权限由系统管理。

```bash
skill_dir="$HOME/.agents/skills/social-science-literature-search"
python3 "$skill_dir/scripts/setup.py" check
python3 "$skill_dir/scripts/setup.py" openalex --terminal
python3 "$skill_dir/scripts/lit.py" budget
python3 "$skill_dir/scripts/lit.py" zotero-check
```

macOS 可去掉 `--terminal` 使用本机弹窗。Linux 用交互式终端的隐藏输入，或让 Agent 复用已配置的 `OPENALEX_API_KEY`。项目目录与公开仓库都不应保存密钥。 [Agent 配置指引](references/setup.md)

</details>

## 实际使用示例：特朗普的政治注意力

第一条消息可以附上 Word、PDF、Markdown 或已有书目，也可以只写一个还在形成的想法。比如：

> 我想研究特朗普第一任期内，同一个 Twitter 账号对国会的公开沟通，在统一政府和分立政府下有什么变化。他是在推进政策、动员本党，还是回应政治冲突？我附了一份早期研究构想。请先给我文献地图和检索计划，等我确认再检索。

以下是该选题可以得到的交付物。例子展示工作粒度，文献数量、附件和证据范围由实际任务决定。

| 阶段 | 你提供或确认什么 | 你会拿到什么 |
| --- | --- | --- |
| **1. 选题与文献地图** | 一句想法或一个文件。确认研究问题、边界、优先板块。 | 可执行的主题地图。示例包括总统公开诉求、分立政府与战略冲突、总统代表性、总统作为政党领袖、政治注意力与议程、选举激励、回应性修辞与归责、数字总统制、政治文本测量。每个板块附研究用途、种子文献、检索词、检索路径和待补缺口。比如把 Canes-Wrone 的公开诉求研究放到总统领导板块，把过程追踪放到机制与方法板块。 |
| **2. 检索与 Zotero 归档** | 确认计划。若有截止日期、数量上限或优先材料，可一起说明。 | 按板块组织的 Zotero 文献集合和筛选报告，说明哪些是核心研究、每个主题检到了什么、有哪些空缺，以及条目和全文的归档状态。遇到需机构访问的文献会给出人工清单。你下载到 `manual_downloads/` 后，可以让 Skill 核对版次和范围，归入对应条目。 |
| **3. 逐篇阅读** | 可点名文献、指定深度、说明读给谁用。批量阅读时确认建议的篇目与深度。 | 独立的 General 通用笔记、Project 项目导向笔记，或两种都要。深度笔记用分层 bullet point 串起论点、理论、假设、检验、数据、结论和局限。例如 Noble 的笔记从政党竞争的理论推到公开攻击的测量，再追问这些证据对你的推文研究能支持什么。重要证据附 ID、原文短摘或忠实转述、可核对的页码。 |
| **4. 跨文献综合与综述草稿** | 确认综述的论证结构、范围和读者。篇幅和引文格式可在此时指定。 | 可按争论或问题查看的论点—证据矩阵、理论图或方法库，以及综述提纲和草稿。比如对照“总统针对不同对象公开施压”和“媒体议程促使总统回应”两种解释，分别列出支持、反证、推断边界和仍需补查的来源。 |

### 哪些事情需要你决定？

- **计划**。Agent 先给具体方案和默认优先级。你确认研究范围后才开始检索。不同研究设计会实质改变文献范围时，Agent 会主动问。
- **读多少、读多深**。如果你指定了篇目和深度，直接采用。指定单篇但没给深度，默认深度阅读。批量任务中，Agent 先给分配建议，例如优先精读核心与重要反证，其他按需重点阅读或初筛。你在阅读开始前确认方案。初筛适合判断要不要继续读，重点阅读适合回答指定问题，深度阅读适合重建整篇或完整指定章节。
- **权限、改题和综述定稿**。开通本地权限、获取机构全文和确认难以自动匹配的版本可能需要你参与。选题改变时，可让 Agent 保留旧工作并提交修订计划。综述提纲和草稿分开确认。

想单独执行一步也可以，例如「将这两篇做深度 General 笔记」「只提取方法和页码证据」或「继续昨天的检索，先补反方文献」。

## 状态和文献放在哪里

Zotero 保存书目与附件。项目的 `search_results.csv`、`manual_acquisition.html` 和 `unavailable.csv` 记录检索与缺全文情况。`reading/` 保存笔记、证据和综述，`workflow.json` 与 `.workflow/` 保存确认与修订。继续工作时打开同一研究目录即可。因扫描件或版面难以核对时，笔记会标明已读范围及待核内容。

[分阶段流程](references/guided-review.md) · [Zotero 与人工补档](references/acquisition.md) · [原文阅读](references/reading.md) · [证据与文献综合](references/synthesis.md)

## 开发测试

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts python3 -m unittest discover -s tests -v
```

测试使用临时项目和模拟服务。研究原件、密钥和项目日志留在本地研究目录。
