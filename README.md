# AI_Relay_Station
用来存储中转站的代码

## 家庭办公聊天

基于 Open WebUI 0.13.5 和 Python 3.12，使用独立 systemd 服务及 SQLite。浏览器打开部署实例的 HTTPS 地址，通过账号登录。公开注册已关闭。

## 第一次使用

1. 打开左下角头像 → 设置 → 管理员 → 外部连接，编辑 OpenAI 兼容连接。国内 Kimi 的 Base URL 为 `https://api.moonshot.cn/v1`。在 HTTPS 管理页面填写本人服务商密钥，保存并刷新模型列表。
2. 新建聊天，选择支持图片输入的模型。在工作区的模型设置中开启 Vision 和文件上传。用输入框旁的加号选择图片、Excel 或 Word 后提出问题。
3. 在实例中打开 `/office-balance`。当前支持 DeepSeek 官方接口和 Kimi 国内官方接口；其他自定义连接会显示支持状态。

## 附件

图片作为视觉输入。Office、PDF 和文本附件由独立的限时进程提取正文。每次最多 3 个文件，单个原文件和提取后的 UTF-8 正文各限 16 MiB。正文大小包含工作表名、分隔符和换行。启用原生文件工具的聊天可按需分段读取长附件。全文发送时，聊天历史和附件合计还受所选模型的上下文长度限制。

| 类型 | 格式与处理范围 |
| --- | --- |
| 文档 | DOC、DOCX、RTF、ODT；提取正文，DOCX 含表格文本 |
| 表格 | XLS、XLSX、XLSM、ODS、CSV、TSV；Excel 提取各工作表和已保存的公式结果 |
| 演示 | PPT、PPTX、PPTM、ODP；提取幻灯片文字 |
| PDF | 提取文字层；纯扫描件可先 OCR，或将页面作为图片发送 |
| 文本与数据 | TXT、Markdown、HTML、JSON/JSONL、XML、YAML、TOML、INI、日志、SQL 和常见代码文件 |

站点逐个处理上传文件，前一份完成入库后才处理下一份。解析器一次只启动一个工作进程，最多容纳 6 个请求，排队最长 60 秒。内置加载器收到本地队列的 503 和两秒重试提示时会重试一次，格式或大小错误直接显示中文原因。上传和聊天读取使用不同的限额。全文模式下，文件查询超过 48,000 字符时按关键字提取片段，返回字符偏移供后续分段读取。自动拼接上下文时也会标注节选，显式要求全部文件使用完整上下文的请求保留原行为。

支持带 BOM 的 UTF-16、UTF-8 及常见 GBK/GB18030 中文文本。旧版 Office 建议使用未加密的文件。聊天消息和附件可保留在实例中，提问会把相关内容发往选定的服务商。

开启原生工具调用、具有文件权限的聊天可以直接要求“生成并附上 测试.xlsx”。工作簿支持一个工作表、文本和数值等单元格，会作为当前账号的可下载附件保存。部署时将 `workbook_export.py` 放到应用目录，并运行 `deploy/install_personal.py` 注册工具。

## 个人 API 和模型

登录后进入「设置 → 个人 → 管理连接」，点击加号即可在原生连接窗口配置模型。旧书签 `/personal-models` 会打开同一设置。每个账号可分别管理多个 OpenAI Chat Completions 兼容模型。可选择 OpenAI、DeepSeek、小米 MiMo、Kimi、智谱 GLM、阿里云百炼、硅基流动、Gemini、Claude、Grok、OpenRouter、Groq、Mistral 或自定义地址。国内服务商预设使用标准 API 地址，专属套餐、工作区和其他区域可填写自定义地址。选择预设并输完密钥后，离开密钥输入框会查询服务商的模型列表。自定义地址可点「获取模型列表」；列表不可用时仍可直接填写模型 ID。展示名称留空时使用模型 ID。服务商返回的模型可能包含嵌入、语音等其他用途，请选择支持聊天的模型。填入显示名称、公网 HTTPS Base URL、服务商的模型 ID 和本人的 API Key，保存后可直接在聊天的模型列表中选择。密钥加密保存在数据目录下的 personal-models.sqlite3，备份时需同时保存 WEBUI_SECRET_KEY。更换地址需重新输入密钥。

使用 OpenAI 官方地址时，GPT-6.2 Sol 和 Astra 的纯文本聊天走 Chat Completions，网页附带工具或对话含工具历史时走 Responses。两种请求均使用当前账号连接的密钥。部署个人模型功能时，把 `personal.py`、`personal_protocol.py` 和 `personal_errors.py` 一起放入应用目录。

智谱官方预设支持 GLM 的 `thinking`。GLM-5.4 始终思考，关闭思考或使用 none、minimal 时会采用 low，仍会产生推理用量。预设服务按 TLS 主机名分开复用连接，每次请求使用独立的 Cookie 容器。已校验的公网地址最多缓存 30 秒，建连失败可重试一次。流式回复中断会发送错误事件，不会自动重发已开始的请求。

个人模型列表、修改、删除及推理按当前登录用户鉴权。管理员明确共享的基础模型沿用站点授权配置。Open WebUI 0.13.5 的聊天模型集成使用 deploy/install_personal.py 安装，升级版本前须核对补丁与账号隔离测试。

个人和管理员共用 Open WebUI 的连接设置组件。服务端补丁装入虚拟环境后，前端需使用同版本的源码构建。在装有 Node.js 22 的构建机上，下载并解压 PyPI 发布的 open-webui 0.13.5 源码包，运行 `sh deploy/build_frontend.sh /path/to/open_webui-0.13.5`。把生成的 `build/_app/immutable/` 合并至 wheel 的 `open_webui/frontend/_app/immutable/`，保留旧的哈希资源供已打开的聊天使用。备份后替换该目录下对应的 `_app/version.json` 和 `index.html`，最后重启服务。

简体中文补译保存在 `deploy/zh-CN.json`。构建脚本将它合并到当前版本的原生语言包，检查空白条目和插值变量，再生成带内容哈希的前端资源。升级 Open WebUI 时，需对照新版词条更新补译并重新构建。

## 部署与运维

应用目录为 `/opt/office-webui`，数据目录为 `/var/lib/office-webui`。备份应同时保留应用数据和仅 root 可读的 `/etc/office-webui.env`。TLS 使用服务器已有的 IP 证书，Nginx 在 8443 接受访问并转发到回环地址 18765。

安装采用该版本官方发布包中 `backend/requirements-slim.lock` 的 Linux CPython 3.12 依赖与预构建 Open WebUI wheel。使用虚拟环境按 slim 锁文件安装后，单独以 `--no-deps` 安装 `open-webui==0.13.5`，再安装 `openpyxl==3.1.5` 和 `defusedxml==0.7.1`。安装配置见 deploy/。启用 Nginx 配置前，将模板中的 relay.example.com 替换为实际证书名和站点地址。首次启动需要在环境文件中设置随机的 WEBUI_SECRET_KEY、EXTERNAL_DOCUMENT_LOADER_API_KEY，以及 WEBUI_ADMIN_EMAIL、WEBUI_ADMIN_PASSWORD。管理员创建后可移除后两项。部署时将 CORS_ALLOW_ORIGIN 与 WEBUI_URL 设为实例的 HTTPS 地址。

`systemctl status office-webui` 查看状态；`systemctl restart office-webui` 重启。更新主版本时重新验证附件解析、登录鉴权和扩展路由。pytest 覆盖 Office 解析、大小限制、鉴权及余额服务商契约。

## 办公站出站转发

模型列表、推理请求和余额查询均使用办公服务账户的独立策略路由。Mihomo 提供 office-tun，规则表 21875 对应该账户，隧道不可用时其外部连接会失败。回环上的 Nginx 和文档解析继续走本地。其他服务使用原有路由。入口、数据库及业务 API 保持现有配置。

六个国内预设（DeepSeek、Kimi 国内、小米 MiMo、智谱、阿里云百炼国内、硅基流动国内）通过 DIRECT 从服务器出站，海外预设通过 Office 代理。自定义地址按实际目的 IP 分流，中国大陆 IP 走 DIRECT，其余走 Office。个人模型先解析并校验公网地址，再固定 IP 发起 HTTPS；TLS 域名仅用于匹配分流规则。大陆 IP 规则使用 MetaCubeX 的 cn.mrs，每日刷新，缓存位于转发器状态目录的 rules/mainland-ip.mrs。

部署模板在 deploy/egress/。实例的控制接口使用权限受限的 Unix socket，订阅地址在服务器 /etc/office-egress/sources（主、备两行），节点在 /var/lib/office-egress/nodes.yaml。两者按 0600 管理。仅引入订阅的节点参数，路由、TUN 和控制接口由项目配置。Office 组每 5 分钟检测可用性，使用 url-test 自动选择低延迟节点，延迟相差不足 150 毫秒时尽量保留当前节点。失联节点继续参与复测。订阅文件没有变化时，刷新任务仍需验证当前出口。应用和转发器由 systemd 管理。

服务器每日依次尝试主订阅和备用订阅。每个源先通过办公服务账号的网络下载，失败后再由刷新进程直接下载。刷新失败保留最近可用版本；切换时网络探测失败会恢复旧节点。检查定时器可用 `systemctl list-timers office-egress-refresh.timer`。如遇订阅源 IP 鉴权，可从已获订阅授权、可 SSH 登录服务器的电脑运行 `python3 deploy/egress/sync_local.py`（需要 httpx，可通过 OFFICE_SSH_TARGET 或本地 .private/ssh-target 指定 SSH 目标）。脚本从服务器读取地址，在本地获取订阅，经 SSH 同步，密钥不进入命令行或项目文件。

文档扩展依赖见 deploy/requirements.in。Ubuntu 的旧版 DOC/PPT 读取命令来自 catdoc 包。将 document_formats.py 与 extractor.py 同目录部署；解析器使用单独的进程与内存、CPU 限制。

启用原生工具调用和知识库工具的聊天中，有知识库工作区权限的账号可以要求“创建一个名为『项目案例』的私有知识库”，也可以指定将本次对话整理为初始文档。要继续写入，可说“把刚才的整理稿存进已有的『项目案例』私有知识库”，也可以直接指定知识库 ID。工具按当前账号验证私有库归属，并读回文件正文和关联记录后返回结果；对同一库重试保存相同原稿可以复用已有上传。全文模式支持按关键字检索、读回文件；启用向量检索时仍需配置可用的向量库和嵌入服务。开启跳过向量化的选项后，知识库文件和记忆使用本地关键词匹配。对话工具创建和追加文档每次最多写入 2 MiB 的 UTF-8 Markdown。更长的原稿可以直接作为文件上传。模型单次可生成的内容另受输出 token 上限约束。

既有实例会优先读取数据库中的 `rag.file.max_size`，升级时请同步设为 16。部署模板的 Nginx 请求体上限为 24 MiB。

服务端部署时将 `app.py`、`office_search.py`、`private_knowledge.py` 和其余运行模块一起放入应用目录。安装机需要 Git，`deploy/fulltext.patch` 和 `deploy/attachments.patch` 应与 `deploy/install_personal.py` 放在同一目录。备份后用服务虚拟环境的 Python 执行该安装脚本，核对补丁已应用并重启服务。修改 systemd 单元后先执行 `systemctl daemon-reload`。
