# 翼爪龙联工具箱

主界面 → 小说库 / 游戏库。两边都能抓取、人工审核、预览，确认后才提交。

| 文件 | 干什么 |
| --- | --- |
| `dracalon_gui.pyw` | 桌面主界面（双击打开，Tkinter） |
| `启动.bat` | `.pyw` 没关联时的兜底启动 |
| `qidian_shelf.py` | 起点书架导出 + 作品介绍页补全（简介/封面/字数/标签） |
| `dracalon_upload.py` | 小说推荐 `POST /v1/novel/recommend`（签名 / 去重 / 账本） |
| `steam_game.py` | Steam 商店页 / 创意工坊解析（封面 / 简介 / 截图 / 开发商 / 标签 / MOD 所属游戏） |
| `dracalon_game.py` | 游戏/桌游/MOD 推荐 `POST /v1/game/recommend`（类型 / 分类法 / 校验 / 提交 / 账本） |
| `dracalon_lookup.py` | 站内查重（小说 / 游戏，OpenAPI 或网页两条路） |
| `dracalon_net.py` | 站内请求节流 / 熔断 / 缓存（防止请求轰炸） |

## 主界面

双击 `dracalon_gui.pyw`（无黑框）或 `启动.bat`。顶部四个入口：**首页 / 小说 / 游戏 / 设置**。

- **小说页**：批量，先登录再抓书架，勾选后提交。
- **游戏页**：一次一款，粘链接 → 抓取 → 改简介/增删截图 → 提交。

两个页面共用「设置」里保存的 AccessKey，签名只在 `dracalon_upload.py` 里实现一次，游戏那边直接复用。

## 设置与凭据

顶部「设置」页：

- 可视化填写 AccessKey / AccessKey Secret / 接口地址；
- 点「保存并加密」后立即写入 `state/credentials.dat`，**文件里没有明文**；
- 加密用 Windows DPAPI，密钥由当前 Windows 用户托管，换用户或换机器都解不开；重装系统后需要重填；
- 「显示」临时解密到输入框，15 秒后自动重新隐藏并清空；
- 输入框屏蔽 Ctrl+C / Ctrl+X / 右键菜单 / Shift+Insert，无法从界面复制走；
  **注意**：这只挡顺手复制，挡不住截屏、录屏或用别的程序读内存；
- 「验证凭证（只读）」调用 `GET /v1/account/profile`，只验证签名和绑定会员，不提交任何内容；
- 如果检测到旧的明文 `dracalon_config.json`，会提示并可一键删除。

读取顺序（`dracalon_upload.load_config`）：

```
环境变量 DRACALON_AK / DRACALON_SK  >  加密存储  >  dracalon_config.json（若存在）  >  内置默认值
```

所以配置文件全部删掉也能正常跑；环境变量保留给临时覆盖/调试，注意它不会加密。

## 小说库

```bash
python qidian_shelf.py login     # 首次扫码
python qidian_shelf.py crawl --detail
python qidian_shelf.py enrich    # 单独补详情
python qidian_shelf.py parse 页面.html   # 解析另存的页面
```

产物在 `out/`：CSV / JSON / XLSX，外加 `_detail.json`（简介、封面、字数、标签）和 `_covers.json`。
抓取前会等页面把登录状态读出来（最多 40 秒），不会再把"还在加载"误判成"没登录"。

提交：

```bash
python dracalon_upload.py taxonomy   # 拉分类法，生成分类映射模板
python dracalon_upload.py plan       # 预览
python dracalon_upload.py send       # 提交（默认每天最多 30 条）
```

新版字段：分类 / 标签按接口建议传字符串 ID；如果导出数据或配置里有 `attachments`，会作为附图一起提交（最多 6 张）。

### 站内查重

抓完书架会**自动查重**，也可以点「查重」手动跑：

- 有 AccessKey 时走 `GET /v1/novel/list?keyword=书名`（官方接口，准确）；
- 没有凭证时请求 `https://www.dracalon.com/novel?keyword=书名` 解析网页卡片；结果缓存 24 小时，每轮最多查 20 本（其余标记「未查」）；
- 书名归一化后完全相同 → 标记「已收录」；同名但作者不同 → 标记「同名」，交人工判断；
- 命中项会标色、写进「查重」列，并**默认从提交列表里取消勾选**；
- 弹窗列出重复书目：选「是」保留并继续，选「否」保持移除。

## 游戏库

一次一款。**新版接口区分「数字游戏 / 桌游 / 游戏 MOD」**（`kind`），MOD 还要填所属游戏名。

| kind | 含义 | 平台 `platforms` | 所属游戏 `host_game_name` |
| --- | --- | --- | --- |
| `digital` | 数字游戏（默认） | 至少 1 个 | — |
| `tabletop` | 桌游 | 至少 1 个（可选 `tabletop`） | — |
| `mod` | 游戏 MOD | 可以不填 | **必填**（1–120 字） |

Steam 抓取仍是一次一款，但表单可以手工填（MOD 常常来自 Nexus / 创意工坊，不一定是 Steam）：

1. 粘贴商店链接、**Steam 创意工坊链接**（如 `https://steamcommunity.com/sharedfiles/filedetails/?id=3362756221`），或本地保存的 HTML 路径
2. 「抓取这款游戏」：商店页按数字游戏处理；创意工坊自动识别为 **MOD**，并自动填「所属游戏」（如 Stellaris）和创意工坊链接。抓完会自动跑一次站内查重
3. 人工检查：名称、推荐类型、所属游戏（MOD）、开发商/发行商/发售日、简介、截图（可写说明）、平台、类型/标签、外部链接、授权类型
4. 「站内查重」→「预览提交内容」→「提交游戏推荐」

抓取字段（与旧版一致）：

| 字段 | 来源 |
| --- | --- |
| 封面 | `img.game_header_image_full` 的 `src`（原始中文头图） |
| 简介 | `#game_area_description`（「关于此游戏」），**剥掉其中所有图片**，保留段落和列表 |
| 截图 | 轮播数据里的 `screenshots[].full`，去查询串；默认取 6 张，界面可调 0–8 |
| 开发商 | `#developers_list a` |
| 发行商 | 另一个 `div.dev_row` 里的链接 |
| 发售日 | `.release_date .date` |
| 平台 | `.platform_img.win/mac/linux` → `windows / macos / linux` |
| 外部链接 | `a.linkbar`（Discord、X、YouTube、Instagram、官网…），去掉 `linkfilter` 包装，按名字/域名映射类型 |
| 标签 | `a.app_tag`（只作参考，不自动提交） |

创意工坊（MOD）页面额外：标题 `.workshopItemTitle`、简介 `.workshopItemDescription`（同样剥图片）、封面 `og:image`、所属游戏 `.apphub_AppName` / `.breadcrumbs` 的 `/app/<id>`、作者 `.friendBlockContent`、标签 `a[href*=requiredtags]`、物品 id 从 URL 的 `?id=` 取。

新增/变化的提交字段：

- **`kind`**：`digital` / `tabletop` / `mod`，界面单选；MOD 必须填 `host_game_name`（所属游戏名），平台可留空。
- **平台**：`windows macos linux ios android switch ps5 ps4 xbox web tabletop` 全量支持，界面 11 个复选框。
- **类型 / 标签**：先点「获取游戏分类法」（`GET /v1/game/taxonomy`，缓存 `state/dracalon_game_taxonomy.json`），再用「选择类型…」（最多 5 个）/「选择标签…」（最多 20 个）。ID 按新版建议**传字符串**。
- **截图**：最多 8 张，每项 `{url, caption?}`，界面可双击编辑说明；地址支持 http(s) 或 `/` 开头的站内路径。
- **封面**：同样支持 http(s) 或 `/` 开头的站内路径。
- **外部链接**：最多 6 条，至少一条「获取途径」；MOD 常用 `nexusmods` / `steam_workshop` / `curseforge` / `modrinth`。
- **授权**：`authorization_type` 默认 3（未获授权），`authorization_confirmed` 固定 1。

提交前本地校验（按新文档）：

- `game_name` 1–120 字；`intro` 去掉 HTML 后 10–5000 字
- 数字游戏 / 桌游至少一个平台；MOD 可不填
- `external_links` ≤6 且至少一条获取途径
- `genre_ids` ≤5、`tag_ids` ≤20、`screenshots` ≤8
- 封面 / 截图地址必须是 http(s) 或以 `/` 开头的站内路径

### 游戏查重

抓完或点「站内查重」时，对照 `https://www.dracalon.com/games`：

- 有 AccessKey：`GET /v1/game/list` 分页拉全量（每页 48 条，94 条约 2 次请求，缓存 1 小时），按原名、译名、开发商匹配；
- 没有凭证：默认**只按标题/别名做站内搜索**（1–3 次，搜索缓存 30 分钟），**不再自动逐页抓全量**；只有命令行 `check --force` 才允许网页全量（页数上限 10，1.5 秒/页）；
- 同名同类型 → 标记「已收录/同名」；同名但类型不同 → 「同名待确认」；标题包含或同开发商且名称相似 → 「相似」；
- **别名匹配**：Steam 名称常是「英文™ / 日文」多段（例如 `Angels with Scaly Wings™ / 鱗羽の天使`），会拆成别名去站内搜索；命中候选后打开站内详情页，比对 **Steam appid**（MOD 比对创意工坊 id）来确认是否同一作品。这样站内用民间译名《鳞翼天使》也能认出来；
- 结果显示在页面顶部横幅，出现匹配时可以点「打开站内页」核对；不会自动提交，也不会自动删除你的填写。

配额：新版每个会员每天最多 **30 条**（北京时间 0 点重置，撤回不计）。本地账本也会拦截相同「获取途径」链接，避免重复发请求。

命令行：

```bash
python steam_game.py fetch 3966510 --max-shots 6 -o out/steam_3966510.json
python steam_game.py fetch "https://steamcommunity.com/sharedfiles/filedetails/?id=3362756221" -o out/workshop.json
python steam_game.py parse "Steam 创意工坊__Animated Dragon Portrait.html" -o out/workshop.json
python dracalon_game.py taxonomy                        # 拉游戏分类法并缓存
python dracalon_game.py check -i out/steam_3966510.json # 只读查重（支持别名 + appid 确认）
python dracalon_game.py plan -i out/steam_3966510.json  # 预览 + 校验
python dracalon_game.py plan -i out/workshop.json --kind mod --host-game Stellaris
python dracalon_game.py send -i out/game_payload_3966510.json --yes
```

`send` 不加 `--yes` 只打印内容，不会发请求。

## 关于接口

- 小说：`POST /v1/novel/recommend`，接收书名/作者/来源链接/封面/简介/分类/标签/字数/连载状态/附图（`attachments`）。
- 游戏：`POST /v1/game/recommend`，接收 `kind`（数字游戏/桌游/MOD）、`host_game_name`、平台、类型/标签、截图等；绑定会员需要**已绑定有效邮箱**。
- 查询：小说 `GET /v1/novel/list` / `detail` / `taxonomy` / `random`；游戏 `GET /v1/game/list` / `detail` / `taxonomy` / `related`。查重和分类法都走这些只读接口。
- 两个推荐接口都只提交"推荐"，进人工审核（`status=0`），**没有上传正文/游戏文件的通道**。
- 配额：每个会员每天最多 **30 条**，按北京时间 0 点重置，撤回不计；超出返回「今日推荐次数已达上限」，工具会识别并写进账本。
- 防重复：小说按 `source_url`；游戏按 `external_links` 里任一链接与已收录/审核中的条目比对。已收录 / 审核中 / 被驳回后 7 天内，服务端会拒；本地账本也会跳过已提交的链接。

## 限流与请求策略（避免轰炸站点）

目标是**先减少请求，再谈提速**：

- **统一 UA**：API 和网页请求统一发送正常桌面 Chrome UA（默认 `Chrome/131.0.0.0`），不再使用 `python-requests` 默认 UA；需要按站点要求调整时，配置 `user_agent` 或改 `dracalon_net.DEFAULT_UA`。
- **优先官方 API**：`openapi.dracalon.com` 的列表 / 详情 / 分类法接口。官方限制是单 IP 300 次/分钟、单凭证 120 次/分钟；工具默认按 **0.6 秒/次**（约 100 次/分钟）串行调用，留余量。
- **不自动全量爬网页**：没有凭证时游戏查重默认只按标题/别名做站内搜索（1–3 次），不再每次抓 8 页全量；只有命令行显式 `dracalon_game.py check --force` 才允许网页全量（页数上限 10，1.5 秒/页）。
- **缓存**：游戏索引 1 小时、游戏搜索 30 分钟、游戏详情 1 小时；小说索引 30 分钟、小说查重结果 24 小时、小说搜索 30 分钟。重复查同一批书/游戏通常 0 请求。
- **小说批量查重**：有凭证时先拉一次小说索引（默认最多 20 页 × 60 条），本地匹配，几百本书通常不再逐本请求；没有凭证时每轮最多查 20 本，其余标记「未查」，下一轮可继续。
- **熔断**：网页返回 429 / 503 / 520 / 522 / 524 时，自动暂停对该站点请求 15 分钟（`state/site_guard.json`），期间快速失败，不会继续重试；建议配置凭证走 API。
- **起点补详情**：GUI 默认把每本间隔从 1.8–2.7 秒降到 1.2–2.1 秒；仍保留保守间隔，避免触发验证码。

## 合规

- 小说只读你自己账号下的书架；介绍页是公开页面，只取书目元数据，不抓章节正文。
- 游戏只读 Steam 商店页的公开信息，不碰客户端、不下载游戏内容，也不抓 DLC。
- 不绕过付费墙、不伪造身份；提交走官方开放接口，附带的都是公开宣传素材（封面、截图）。
- 请求量很小：一次一款游戏、一次一个分组；页间有延时。

## 打包分发

```bash
python build.py        # 或双击 build.bat
```

产物在 `dist/翼爪龙联工具箱/`，**不带 Python 运行时**，整包只有几百 KB：

- 目标机器需要自己装 **Python 3.9+**（安装时勾选 Add to PATH）；
- 首次双击「安装依赖.bat」：在程序目录创建 `.venv`，安装 requests / bs4 / lxml / playwright；
- 之后双击「启动.bat」使用；需要桌面图标就双击「创建快捷方式.bat」；
- 有 `wheels/` 目录时会优先离线安装，没有就走 PyPI；
- 图标取自 `assets/app.ico`（源文件是 `素材-该文件夹不打包/t2.ico`，源素材不随公开仓库分发），窗口和快捷方式都用它；
- 起点书架抓取需要目标机器装有 Chrome 或 Edge（走系统浏览器，不打包内核）。

## 环境

- Python 3.9+
- `pip install playwright beautifulsoup4 lxml requests`
- 可选：`pip install pillow`（界面里显示封面/截图的缩略图；不装也能用，只是显示占位）
- 本机装有 Chrome 或 Edge（抓起点书架时用）
- 凭据加密依赖 Windows DPAPI（仅 Windows；其他系统只能临时用环境变量）
- 依赖用分发包里的「安装依赖.bat」安装，不需要构建机预先打包

## 常见问题

**Steam 抓取报证书错误？**
部分网络环境下 Python 不信任 Steam / Steam 社区的证书链（浏览器却能打开）。脚本会自动退回不校验证书再试一次，只用于读取公开商店页 / 创意工坊页，并打印一条 warning。

**页面提示"当前配置未登录"？**
登录态过期，重新点「① 登录」。抓取前现在会等最多 40 秒读登录状态。

**游戏简介被截断/太乱？**
Steam 的「关于此游戏」结构不统一，脚本按块级元素分段、剥图片。抓完可以在界面里直接改，或点「恢复 Steam 原文」重来。

**提交后被驳回？**
同一链接 7 天内不能再提。删掉 `state/dracalon_game_submissions.jsonl`（或 `state/dracalon_submissions.jsonl`）里对应记录，到期后再提交。

**数据存在哪？**
`out/` 是导出与草稿，`state/` 是账本、分类法缓存、游戏库查重缓存、图片缓存、`gui.log`。都别提交到 Git。

**查重没结果 / 报错？**
- 小说：没有 AccessKey 时会请求小说库网页，可能被限流或改版；稍后重试，或在「设置」里填凭证走官方接口。
- 游戏：没有 AccessKey 时默认只做「标题/别名搜索」，**不再自动抓全量索引**；要全量请用命令行 `python dracalon_game.py check --force`（慢，且会增加站点请求）。想强制重查可删对应缓存，或加 `--force`。
- 如果提示「站点返回 HTTP 520 / 已暂停请求」：说明触发了站点熔断，等 15 分钟或删除 `state/site_guard.json` 后重试；最好配置凭证走 `openapi.dracalon.com`，不要继续刷新网页。
- 数据缓存：`state/game_index_cache.json`、`state/game_search_cache.json`、`state/game_detail_cache.json`、`state/novel_index_cache.json`、`state/novel_lookup_cache.json`、`state/site_guard.json`。

**抓取时报 `No module named 'requests'`？**
说明启动 GUI 的 Python 没装依赖（常见于直接双击 `.pyw`，或分发包还没跑过「安装依赖.bat」）。现在程序启动时会自动寻找当前目录或上级目录里的 `.venv` 并用它重启；`启动.bat` 也会优先用 `.venv`。如果仍然报错，运行程序目录的「安装依赖.bat」后再启动。

**启动没反应 / 报错？**
看 `state/gui.log` 的最后几行；如果提示缺少模块，先运行「安装依赖.bat」。

## 文件说明

- `dracalon_gui.pyw` — 主界面（首页/小说/游戏/设置）
- `启动.bat` — 备用启动
- `qidian_shelf.py` — 书架导出 + 介绍页补全
- `dracalon_upload.py` — 小说推荐提交
- `steam_game.py` — Steam 商店页解析
- `dracalon_game.py` — 游戏/桌游/MOD 推荐提交
- `secure_store.py` — 凭据加密存储（Windows DPAPI）
- `dracalon_lookup.py` — 站内查重（小说 / 游戏，OpenAPI / 网页两条路）
- `dracalon_net.py` — 站内请求节流 / 熔断 / 缓存
- `build.py` / `build.bat` — 生成源码分发包（不含 Python）
- `assets/` — 程序图标
- `dist/翼爪龙联工具箱/` — 分发包（生成，压缩这个目录发给别人）
- `out/` / `state/`（含 `credentials.dat`）/ `.qidian-profile/` — 运行时生成，打包时不需要带上

## 许可证

本项目使用 [MIT License](LICENSE)。