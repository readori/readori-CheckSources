# Readori Source Validator for Windows

这是一个可脱离 Readori iOS 工程运行的书源验证工具，包含命令行验证器、Windows 图形界面、静态书源审计工具和 Windows 打包脚本。

## 功能

- 按四阶段流水线验证：自动去重 → 快速扫描（搜索入口；没有搜索的看发现）→ 完整链路（搜索 → 详情 → 目录 → 正文，最后是发现）→ 稳定性复测。
- 去重分三层执行：规范化站点 URL（合并协议、大小写、端口、路径和查询顺序差异）→ 规则指纹（保留同站点的不同有效规则）→ 完整验证后的书名/作者聚合（仅合并同一站点解析到同一本书的变体，避免误删其他站点覆盖）。
- 快速扫描默认每源 8 秒（`--quick-timeout`），搜索确定失败的到此为止，没扫完的照样做完整验证；完整验证和复测各有硬超时，坏源不会拖死整批任务。
- 每个阶段使用独立并发线程池，阶段之间串行传递结果，避免 1000+ 书源同时进行深链路请求。
- 快速扫描会缓存候选书 URL、规则变量和 Cookie，完整验证复用缓存避免重复搜索；稳定性复测重新搜索以发现临时失效。
- 支持并发、复测轮次、失败原因、阶段明细和通过书源 JSON 输出。
- 兼容 Legado/Readori 常见 CSS、XPath、JSONPath、内嵌 JavaScript、动态请求、Cookie、压缩包和部分 WebView/付费源识别。
- GUI 支持选择 JSON 文件或目录、实时进度、取消任务、打开报告目录。
- 统一按最新版 App 判定，结论与 App 的「校验书源」一致，见下文“与 App 一致的判定”。
- `static-tools/capture.py` 提供静态审计、修复、合并和书源生成辅助，不代替联网验证。
- 规则生成：给一个网址，自动做出书源并做全链路验证（`make` 子命令 / 工作台「规则生成」页），见下文“规则生成（R326）”。

## 快速运行（已有 Python）

1. 安装 Python 3.12 或更高版本。
2. 双击 `run_gui.vbs` 打开无控制台图形界面；它会首次自动创建 `.venv` 并安装运行依赖。
3. 也可以先双击 `install_dependencies.ps1`，再双击 `run_gui.vbs`。
4. 把书源 JSON 文件拖进窗口（或点选文件 / 文件夹），点击“开始验证”。并发数、超时等在“高级设置”里。

## 图形界面

默认是新版窗口（左侧：验证 / 工作台 / 规则生成 / 历史报告，支持浅色与深色），页面在 `ui/`，由 `app_window.py`（窗口）和 `ui_bridge.py`（后端，不依赖任何界面库）驱动，验证仍由命令行子进程完成。

- 需要 Windows 的 WebView2 运行时（Windows 11 自带）和 `pywebview`（`requirements.txt`，`run_gui.ps1` 会尝试安装一次）。缺任意一个，或启动时加 `--classic`，就打开旧版窗口，功能照常；原因只提示一次。
- 页面只从本地文件加载，不开监听端口；页面跳不到别的网址，调试工具关闭。页面能调用的只有 `ui/bridge.js` 里列出的那些方法，只能读写在系统对话框里选过、拖进来或本工具自己生成的文件。
- 设置保存在 `%APPDATA%\ReadoriSourceValidator\settings.json`。
- 每次验证会在结果目录写一个 `input.json`，记下当时选的文件或文件夹，历史报告的「再验证一次」「在工作台打开」用它。
- `run_gui.ps1` 安装新版界面组件失败后，隔一天或 `requirements.txt` 变化时再试。
- 自检（不显示任何窗口）：`python .\source_validator_gui.py --self-test-window .\output\self_test_window.log`。
- 工作台和「规则生成」的规则框会边输入边提示写法（按字段类型和光标位置），并指出写错的地方。提示和检查都来自 `validator/rule_assist.py` 的一张表，只列 App 和本工具都支持的写法，每条例子都有测试。
- `ui/dev/` 是开发时用的假后端，打包时不带。

命令行运行示例：

```powershell
python .\source_validator_cli.py `
  --input .\sources.json `
  --report-path .\output\validation_report.json `
  --validated-output .\output\validated_sources.json `
  --validated-output-full .\output\validated_sources_full.json `
  --pipeline staged --quick-timeout 8 `
  --rounds 1 --min-pass-rounds 1 --workers 20 `
  --idle-timeout 180 --no-mirror
```

## 与 App 一致的判定

验证器回答的是“这条书源在 App 里能不能用”，只有一套规则：最新版 App。版本号写在 `validator/app_profiles.py` 的 `APP_VERSION`，界面、报告和提示都从这里取；App 换版本时先对照改动更新规则和 `tests/test_app_parity.py`，再改这一处。旧脚本里的 `--app-version` 参数仍可传，会提示一句并忽略；旧报告、旧设置、旧任务里的版本字段同样忽略。

结论有六种（报告每条结果的 `appVerdict`）：

| 结论 | 含义 | 算通过吗 |
| --- | --- | --- |
| `pass` 可用 | 搜索 → 详情 → 目录 → 正文 全部走通，发现也正常（没有可打开的分类也算正常） | 是 |
| `readable` 可以阅读，发现失效 | 搜索到正文都走通，只有发现出错；分组写明是发现失效、发现目录失效还是发现正文失效，原因在 `detail.discoveryFailure` | 单独算一类，不是失败 |
| `invalid` 失效 | 有一步确定失败，App 里也会失败 | 否 |
| `timeout` 超时 | 复查后仍超过 App 的时限 | 否 |
| `needsInteraction` 需要登录/验证 | 脚本要求打开浏览器或输入验证码 | 否 |
| `needsAppCheck` 需在 App 确认 | 电脑端给不出与 App 相同的结论，要在 App 里校验 | 否 |

`needsAppCheck` 的原因在 `detail.appOnlyReasons`：`webView`（规则要网页渲染）、`tlsChain`（网站没有给全证书链，iPhone 会自动补全）、`blocked`（网站拒绝电脑访问或要求人机验证）、`blankRule`（没写书籍列表规则，App 会猜页面结构）、`largePage`（网页超过 2 MB，App 校验会报网站失效，阅读不受影响）、`longHtml` / `longRegex`（App 校验时只看网页或正则输入的前一段，见下面的已知偏差）、`lateRecheck`（复查才通过，而 App 的复查排不到它）、`noEntry`（没有搜索和发现入口：App 没有可查的步骤，会显示通过，但搜不到书）、`regexSyntax`（规则里有一条正则用了 iPhone 认得、电脑端没有对应写法的语法，电脑无法判断）。搜索到正文另有一步确定失败时仍记失效；搜索到正文都通过、只有发现这部分电脑端判断不了时（发现要网页渲染、发现页超过 2 MB 等，哪怕电脑取到了书）记 `readable`，保留原因并注明发现以 App 为准。

发现放在最后查：搜索到正文没走通的不再查发现，发现出错也不会让能阅读的书源变成失败。发现要求登录或验证的仍记 `needsInteraction`。没有搜索地址、只有发现的书源由发现单独判定，失败就是失败。发现没查完时间就到了的，复查只重试发现，结果只会变好。搜索到正文超时的仍算超时，`detail.hint` 会提示可能只是网站慢，建议单独再验证。

通过书源文件默认包含 `readable` 的书源（`customTag` 为 `⚠️ 可以阅读，发现失效`）；不想要就加 `--exclude-readable`，窗口里是「高级设置」中的勾选框。

报告 `summary` 的计数：`sourceGroupsPassed` 只数 `pass`，`readable` 是可以阅读但发现失效的个数，`failed` 是总数减去这两项，**包含**待确认和需要登录的书源；要单独的数，读 `failedForSure`（失效）、`timedOut`（超时）、`needsInteraction`（需要登录或验证）、`needsAppCheck`（需在 App 确认），四项相加等于 `failed`。命令行最后也按这六类各打印一个数。

时限与 App 相同（`--source-timeout -1`，默认；常数在 `validator/app_profiles.py`）：

- 每个书源走完搜索、详情、目录、正文、发现最多 20 秒；一次 100 个以上时 15 秒。App 设置里默认的 180 秒只是上限，校验时用的是这里的数。
- 一次两个以上时，超时的会在低并发（2 个）下再查一次，时限 45 秒；只校验一个时没有复查。
- 书源写了请求间隔（`concurrentRate` 是纯毫秒数）的，多给 4 个间隔的时间，最多 60 秒。
- 单次请求 30 秒。修复书源时，耐心复查 45 秒，改好后的校验 30 秒。
- 网站写明「搜索间隔 N 秒」（R340）：不超过 30 秒且时间够，等一次再搜；否则记 `搜索失效`，秒数在 `searchInterval`，过一会儿再单独验证。修复时同一个书源的每次搜索都先等够；复查碰上间隔提示时等够再查一次，最多一次。
- 目录里不少章节没有链接，或列出的分页比页面写的总页数少，仍算通过，`tocNote` 写「目录可能不完整」（R340）。
- 文件类书源（`bookSourceType` 为 3）的 `downloadUrls` 取不到地址时，详情算失败。
- 同一个网站同时最多检查 2 个书源（与 App 相同），超时复查时 1 个；`--workers` 再大也不会超过。
- 快速扫描先走一遍搜索（没有搜索的走发现）：确定失败的直接用这次的结论，不再重复请求（有搜索间隔的网站会拒绝第二次搜索）；没看完的不下结论，接着做完整验证。电脑想跑得更快就调并发数，不要缩短时限；自己填的时限会让结论与 App 不同。

几条容易误会的规则（与 App 相同）：

- 书源没写 `User-Agent` 时，网页请求和脚本请求都用桌面版 Chrome 128（与 Legado 的默认值相同）；写成 `"null"` 时电脑端不发这一项，App 发出的是空值，极少数网站对两者的反应可能不同。`java.getWebViewUA()` 返回 iPhone 系统网页自己的标识，脚本取用时才会发出去。
- 脚本请求的请求头：`java.ajax`、`java.connect(地址)` 带书源 `header` 里写的；`java.get` / `post` / `head`、`java.connect(地址, 请求头)` 只带调用时给的。两种都不会自动加 `Referer`，只有网页请求才加。`java.post` 没写 `Content-Type` 时，正文以 `{` 开头按 JSON 发，其它都按表单发。
- 第 1 本书的详情或目录返回 404 / 410，或详情页只有很短的「已下架」：同一入口再请求一次，换第 2 本检查，`detail.replacedSample` 有说明。只换一次；剩余时间不到一半、没有第 2 本、第 2 本也下架或没检查完时，保留第 1 本的结论。其它失败不换。
- 正文是「版本过低，已停止使用，请升级」一类提示的，算正文失效。
- 书源自己写的地址里可以有别的地址（`https://代理/https://站点/…`、`?url=https://…`）和成对的花括号；`https://a.comhttps://b` 这样直接连在一起的不发请求。`%0A` / `%0D` 照发；没编码的换行和制表符去掉后照发（与 Legado 相同），只有从网页里猜出来的链接带换行时不用。脚本里的请求也一样。
- 地址折成几行时接成一个：`searchUrl` 另起一行又写了完整地址的只用第一个；`bookUrl` / `tocUrl` / `chapterUrl` 的脚本返回多行文字时算一个地址，`nextContentUrl` 仍是一行一个。
- 详情页规则里的 `@put` 带到目录和正文；多个匹配各占一行；单个值要短于 10000 字，合计不超过 65536 字，超过的 App 不保存，电脑端也丢掉，后面用到它的步骤会取不到，长度记在 `detail.droppedVariableChars`（搜索结果里 `java.put` 的也一样）。
- `@js:` / `<js>` 里的 `{{@规则}}`、`{{//XPath}}`、`@get:{变量}` 会换成取到的值，并且只当作数据，不会变成代码；书籍列表和章节列表的规则里不换，`{{js 表达式}}` 也不换。
- 脚本返回一个对象、后面还有规则时，下一段拿到它的 JSON（`<js>…;obj</js>$.a[*]`）；对象就是最后结果时得到 `[object Object]`，要文字请用 `JSON.stringify`。
- 接口返回 `callback({…})` 时，以脚本开头的规则拿到原文，其它规则拿到里面的 JSON。

分组与标签（写进书源的 `bookSourceGroup` / `customTag`）：

- 通过源的 `customTag` 为 `✅ 完整验证通过（书籍+详情+目录+正文）`。App 的 `searchValidationTier` / `healthStatus` 只认含“完整验证通过”的标签。只有发现失效的写 `⚠️ 可以阅读，发现失效`。
- 导出时去掉以前校验留下的分组（含「失效」的、「校验超时」、「…规则为空」）和 `// Error:` 注释，你自己的分组不受影响。
- `bookSourceGroup` 为验证日期 `MMDD`（洛杉矶时区）。

### 和 App 的结果逐条对照

在 App 里校验同一批书源，再和电脑端报告比：

```powershell
python .\compare_app_results.py .\app_export.json .\output\validation_report.json --csv .\output\differences.csv
```

App 结果可以是带校验结论的书源 JSON（结论在分组和标签里；App 的「导出 / 分享」不带这些，要用备份里的书源文件），也可以是带「App 验证」「书源」「地址」列的 CSV。输出一致率、两个方向各有多少个不同、每个不同的可能原因；一边通过、一边「可以阅读，发现失效」的单独计数（两边都能阅读）；不联网，不输出地址。退出码 0 没有分歧，1 有分歧，2 文件读不了。

已知偏差：

- 本机验证 JS 默认走 Node；没有安装 QuickJS 时 QuickJS 路径只能靠单元测试和 CI 覆盖。
- DES / 3DES 的 CTR 模式（CommonCrypto 支持）在验证器里返回 `!unsupported mode`：加密抛错、解密得空。AES 全部模式、DES / 3DES 的 CBC / ECB / CFB / OFB 与 App 一致。
- App 校验时单个网页超过 2 MB 会判网站失效，正常阅读没有这个限制；电脑端判「需在 App 确认」，并在 `detail.largestResponseBytes` 记下大小。
- App 校验时规则只看 HTML 网页的前 512K 个字符（JSON 到 2 MB 为止都看全），正则只看前 96K 个，取内容的复杂正则（回溯引用、嵌套重复、两个 `.*`）超过 12K 或正则本身超过 4096 字就没有结果；正常阅读没有这些限制。电脑端看全文，某一步的结论靠它、又超过上限时判「需在 App 确认」，长度记在 `detail.largestHtmlInputChars` / `detail.largestRegexInputChars`。书籍列表和章节列表的规则（正则除外）看全文，不受影响；详情页的书名、下一页地址等不影响结论的字段不算。
- 超时复查：App 最多复查 60 个、总共 180 秒，排不上的保持超时；电脑端全部复查，排在 60 个之后或 180 秒之后才开始、又通过了的，判「需在 App 确认」（在 App 里单独校验它可以通过）。
- 没有搜索也没有发现入口的书源，App 显示通过，电脑端判「需在 App 确认」。
- 阅读时 App 会跳过页首重复的「最新章节」，从真正的第一章打开；App 校验不跳，电脑端与 App 校验一致，所以取样的首章可能是最新几章里的一章。
- 修复时判断「网站是否拒绝」（决定能不能试手机版标识）：App 只看没走通那条线停下的那一页，电脑端看检查中的每个请求（含脚本发的），登录提示也在稍长的页面里就算数。电脑端更保守，个别书源 App 会换标识、电脑端不换。
- 修复写入的手机版标识：电脑端固定写 iOS 18.5，App 跟随手机的系统版本。App 的网络设置里填了自定义标识，或登录请求头带 `User-Agent` 时不换；电脑端没有这两项，不检查。
- 修复里等搜索间隔：App 每个书源有总时长和请求数上限，等完会超出就不等，电脑端没有这个上限；页面没写秒数、复查又只差搜索时，App 会再看一次搜索页估计要等多久，电脑端只认页面写明的秒数。
- 时好时坏的网站、对电脑和手机给不同页面的网站，两边可能不同；用上面的对照脚本找出来，在 App 里单独再校验一次。

## 判定规则（与 App 对齐）

验证结论以 Readori App 的实际行为为准：**非空规则的结果原样使用**。

- 正文 / 目录 / 详情 / 搜索的兜底与启发式只在对应规则为空时运行；规则写了但没命中，该阶段就失败，不再靠整页文本、链接猜测、JSON 键猜测或书源名救回。
- 请求只发一次，使用书源自带 Header；不会换默认浏览器 Header 重试。空响应时「无 Cookie 新 Session」重试只用于规则为空且开启 cookie jar 的源；`enabledCookieJar=false` 不保存 Set-Cookie；每个书源独立 Session。
- 文字书源正文规则为空判失败（App 会把章节网址当正文显示）；音频 / 图片书源除外。replaceRegex 或 `##` 把正文清空判失败。
- 执行 `ruleSearch.init`（与 App 一致）；无法识别的规则不再按原文返回。
- 网络错误不再吞掉：failureReason 为 `network error: dns / tls / timed out / connection refused / connection reset / too many redirects / http NNN`，`detail.networkError` 含阶段、类别、URL、状态码。
- 正文与 App 相同，非空即可：很短的正文、「请登录」「VIP 章节」「加载中」这类占位文字也算通过，字数不设门槛。
- R149 对齐（联网重验发现「验证器比 App 严」的误判，括号内为 App 依据）：
  - 规则语义：`class.a b c` 与整个 class 属性整串比较（不是多 token 交集，`RuleEvaluator.swift:1005-1010`）；CSS 步骤的 `select` 包含上下文元素自身（`:1034-1041`）；`ul.xbk` 这类「裸 JSONPath 形」规则在 HTML 内容上先按 JSoup 选择器取（取不到才回退 JSONPath，`RuleType.swift:911-925`）；选择器含 `tbody` 而页面没有 `<tbody>` 时按 HTML5 补隐式 `tbody`（只在规则出现 `tbody` 时做，不换整页解析器）；属性值里无分号的 `&section_slot` 之类不再被解码成 `§ion_slot`（Jsoup 属性规则，文本节点不变）。
  - 详情阶段：不再因书名与目录链接都解析不出而失败（App 目录链接回退书籍链接，`BookSourceEngine.swift:9123-9150`，书名未解析只是信息项）；请求 / 脚本异常、空响应、HTTP 错误页仍失败。已删除 App 没有的「登录页标题」详情判失败。
  - 发现：`exploreUrl` 先按换行、再按 `&&` 拆分；不含 `::` 的段是仅标题的分组头，不当作 URL；`{{...}}` 动作不当分类；`@js:` / `<js>` 分类脚本先执行，再取其输出里第一个有链接的分类（脚本报错的原因记 `js失效`；搜索到正文正常时书源仍可以阅读；脚本正常但没有链接才是 `发现规则为空` 信息项）；发现分支不再有 App 没有的「落地页」守卫（搜索分支保留）。
  - 去掉首页探测：快速扫描与完整验证都不再单独请求站点首页（App 没有这一步）；它曾占用 8 秒快速扫描配额，也可能让搜索入口正常的源被判 `connectivity failed`。站点是否可达由搜索 / 发现请求本身判定。
- R150 对齐（括号内为 App 依据）：
  - 规则里的 `{{js}}` 模板：含 `{{…}}` 的规则是「模板」，结果就是字面量与各 `{{…}}` 求值后的整串，不再交给 CSS / XPath / JSONPath 引擎（`RuleType.swift:533-536`、`RuleEvaluator.swift:665-722`）。`{{…}}` 按第一个 `}}` 结束（正则 `\{\{[\w\W]*?\}\}`，`RuleType.swift:413-416`，不是括号配对），内部可含换行、单个 `}`（模板字面量里的 `{"headers": {...} }`）、`java.put(...);"url"` 多语句（取最后一个值）；`{{…}}` 内 JS 的 `result` 是规则输入。`tocUrl` / `bookUrl` / `nextTocUrl` / `nextContentUrl` / `chapterUrl` 求值后的 `url,{method, body, headers}` 选项会带到各自的请求里（`nextTocUrl` / `nextContentUrl` 的后续页此前丢弃选项）。
  - 发现请求：分类 URL 与搜索一样走完整 AnalyzeUrl 模板（`BookSourceEngine+Flagship.swift:149-150`，关键词为空、页码 1），`url,{method, body, headers, charset}` 选项、`{{js}}` / `{{page}}` 都会应用；此前只对未解析的字符串发 GET。
  - 详情错误 JSON：按 App `isLikelyDetailErrorJSON`（`BookSourceEngine.swift:1598-1636`）判定——`data` / `result` / `book` / `novel` / `info` / `item` 任一非空即不是错误；`success: false` 是错误；否则必须「明确失败文案（认证失败 / 未授权 / 未登录 / 请先登录 / token失效 / token过期 / unauthorized / forbidden / not logged in / login required / 参数错误 / 请求失败 / 请求参数错误）」与「不在 0 / 1 / 200 / ok / success 内的错误码」同时出现才算。只有错误码、或只有 `error` / `login` / `token` 之类字样不再判错。JSON 详情响应只要命中就失败（App 在规则执行前抛错），不再要求书名与目录链接同时为空；带内嵌 JSON 的 HTML 页面不算 JSON 响应。已删除无人调用的 `is_likely_detail_login_page` 与 `CONNECT_TIMEOUT`。
- R155 对齐（Legado 实时对照里「Legado 通过、验证器失败」的规则类差距；括号内为 Legado / App 依据）：搜索落地页守卫只在响应地址不同于请求地址时才生效（`BookSourceEngine.swift:246-262`）；`nextTocUrl` 首页返回多条时按批次一次抓取、子页不再求值，只有一条时顺序追链且每页只取第一条（`BookChapterList.kt:77-104`）；`@get:{key}` 在 `@js:` / `<js>` 段、JS 产出的章节 / 正文地址里也展开（`AnalyzeRule.makeUpRule`）；裸选择器末尾 `!N[:M]` 走 `ElementsSingle` 排除语义；`java.getElements` / `getElement` 接受 Legado 规则（`tag.` / `id.` / `class.` / `text.` / `children` / `@@` / `.N`），`:lt(n)` / `:gt(n)` / `:eq(n)` 与 `[attr=原样值]` 按 Jsoup 解析；有 tocUrl 规则时目录地址不再过分类 / 单章启发式（`BookSourceEngine.swift:9120-9150`）；详情页里 name / kind / tocUrl 之外的字段（含 `@put`）也会求值；`let headers` / `let variables` 在书源脚本里合法；`##` 里的 `.` 不匹配 `\r \u0085 \u2028 \u2029`（Java / ICU）；`outerHtml` 属性一律双引号并转义 `&quot;` / `&amp;`；JS 段里的 `src` 是规则内容而不是上一段结果。列表规则尾部 `@put:{…}` 先对整份内容执行再按基础规则取列表；单个前导 `.` 的 JSON 路径按 `$..` 深度扫描。
- R156 对齐（一批书源里发现的验证器侧模拟缺口）：“全部章节”链接 / 分页下拉的猜测与 App 一致（只在没有 `nextTocUrl` 规则时；有 `chapterList` 规则也照猜；先看分页下拉与 15 章以上的分页列表，都没有候选才跳全部章节页）；跳转页没有任何章节时回到首页，跳转页请求失败时也回到首页；批量验证的目录阶段像 App 一样只看首个非空页并在收集到 16 章后停止（`BookSourceValidator` 目录阶段 `fetchFirstTocPage(chapterLimit: 16)`，`READORI_VALIDATOR_FULL_TOC=1` 恢复完整遍历，调试引擎与测试默认完整遍历），搜索候选只取第一个可接受结果（`maximumResults: 1`）；`node_binary_path` 缓存；`data:` 载体保留类型选项；`exploreUrl` JSON 里的字面换行按 Gson 宽松解析；`//@href` 之类只含属性的 XPath、`[attr~=regex]`、`@Json:{$.a}|{$.b}`、`@js:code##regex##repl`、`a!1@text`、列表项里以单个 `/` 开头的 XPath、`_html` 容器、JSONP 包装、`{{expr}}` 为空时按空串、宽松的 headers 选项、正文规则非空时任何非空白文本都算通过（近似空正文在 details 里标 `contentNearEmpty`）、`startBrowser` 的 `if/else` 块守卫按去字符串 / 注释后的括号栈判断；去重指纹加入 `enabled`。规则非空时不走 `.txt` 单章快捷路径；JSON / XPath 段未命中仍执行后续 JS 段（按 App `segmentYieldsEmptyStringForNextJavaScript` 的分类：JSON / XPath 段总是继续；`@css:`、裸属性与 CSS 形态的段只在列表求值里继续，getString 字段（章节名、更新时间、isVolume / isVip / isPay、作者、简介等）里不继续；正则 / 文本 / 模板段从不继续）；列表项字段按 Legado `BookList.kt` 顺序求值；`java.getElement` 返回列表；章节地址规则为空时用目录页地址；JS 里字符串之外的零宽字符（Cf）被剥掉；搜索 / 探索的 404 / 410 与纯 JS 规则的 4xx 响应体交给规则（401 / 403 / 407 / 408 / 429、全部 5xx 与 Cloudflare 等反爬页仍算失败）；POST body 里的 `<,&page=…>` 分页片段按页展开。`legado_reference/compare_parity.py` 新增两类“Legado 通过、Readori 失败”的有意差异：`legadoInsecureTls`（Readori 因证书校验失败）与 `disabled`（`enabled=false`，Legado 忽略该标志），它们单独列行，并从头条相对通过率的分子分母里剔除。
- R157 对齐（余下的 Legado 通过、验证器失败的规则类缺口）：`<js>` / `@js:` 先于 `&&` / `||` / `%%` 切分（App `RuleType.parseUncached` 与 Legado `splitSourceRule` 一致），`||` 优先级留在选择器段内；列表规则里的 `sel[a:b]` / `[!a:b]` / `[a,b]` 索引范围；`randomUUID` 返回字符串、`java.put` 存列表时按文本；引擎选择时 `jsLib` 与书源注释里的加密标记也计入 Node 路由；JSON 请求体按结构化体补 `Content-Type`（`NetworkManager.swift` `bodyLooksStructured`）、POST 表单体按 Legado `AnalyzeUrl.encodeParams` 逐字段编码；`unescapeHtml4` 只解码带 `;` 的实体（按 Legado 的 commons-text；App 的 `ContentCleaner.decodeHTMLEntities` 只有一张较小的命名实体表，表外实体 Legado 与验证器会解码、App 不会）；探索列表规则为空时预检回退到搜索规则（`BookSourceEngine+Flagship.swift` `effectiveExploreRule`，Accept 头保持不变）；`data:;base64,…` 的 tocUrl 载体通过合理性检查；`{{$.id}}` 这类纯占位符规则；`//h2/a//@href` 这类 XPath 属性；sample-x / 发现链路里搜索作者在详情作者为空时保留（`BookInfo.kt:76-78`）；Node 重放只在可能重放的求值里冻结时钟（`Date()` 返回冻结时刻的字符串）并在拿到有效值后停止；非文本 / 非 UTF-8 响应的原始字节通过 `bodyBase64` 夹具字段传给 `bodyAsBytes`，普通 GET 的 `bodyAsBytes` 单独取字节；HTML 字符串结果带 App 的 `String.prototype.select / text / attr / html / outerHtml / ownText`；章节上下文绑定 `title`（`AnalyzeRule.kt:784`）；`org.jsoup.Jsoup.connect` 可用。搜索 / 探索项的 `kind`、`lastChapter`、`intro`、`coverUrl` 在 bookUrl 规则求值前可作 `book.*` 使用，详情页的 `lastChapter`、`intro`、`coverUrl` 在 tocUrl 规则前同样绑定（`BookList.kt:220-281`、`BookInfo.kt:86-134`；不写入变量表）；目录项 `@put` / `java.put` 的变量延续到正文阶段（`BookChapter.putVariable`）；JS 章节地址规则返回空白时不再回退到字面模板（`BookChapterList.kt:230-241`，条件与 Swift `ruleContainsJavaScriptSegment` 一致）；列表规则里第一段之后的 JS 段对整份当前列表只运行一次（`result` 是各项组成的数组：JSON 模式下是对象，HTML 项是 outerHTML 字符串，带 `toString` / `first` / `last` / `text` / `attr` / `select`），返回值成为新列表（上一段为空列表时 JS 段照样运行；返回 `undefined` / `null` / `""`、空数组或脚本异常得空列表，不回退到逐项求值或绑定的列表；数组里的 `undefined` / `null` 元素跳过；只有 `{}` / `[]` 容器项会被解析回对象；JSON 模式下 `result.toString()` 是 `[` + 各项 JSON 以 `,` 连接 + `]`、每个对象的 `toString` 是其原始 JSON，HTML 模式下是 outerHTML 以换行连接，并带 `html` / `outerHtml` / `text` / `eachText` / `eq` / `first` / `last` / `attr` / `select` / `hasClass` / `remove`；跟在 JS 段之后的每一段都对整份当前列表求值（JSON 模式对列表的 JSON 数组文本，HTML 模式对各项 outerHTML 的拼接；没有经过 JS 的选择器串联仍逐项；但 JS 段返回的是字符串时，该原始字符串作为下一段的内容，返回数组才是列表——`<js>…ajax(…)</js>$.chapter_list`）；`AnalyzeRule.getElements`），`java.getElements` 的 JSON 模式判定同 `SourceRule.init`（显式 `@CSS:` / `@@` / `@XPath:` 与 `/` 开头的规则不是 JSON 模式），`parents()` 在没有 Document 根的元素上返回空，章节地址规则含 JS 时整段字面模板展开分支都不执行，`@js:` / `<js>` 列表规则末尾的 `##` 只切掉不替换；`java.getString(规则, 布尔)` 的布尔是 unescape 开关（`AnalyzeRule.kt:256`）；校验正文样本先对前 16 章按 URL 去重、只留每个 URL 的最后一章（App `keepLastChapterPerURL`、Legado `BookChapterList.kt:119-128`，倒序目录留第一个），再过滤卷、取第一章——在窗口里重复出现的「链接规则为空而取到 baseUrl」占位章因此不再是样本；Jsoup 垫片补 `hasClass` / `first` / `last` / `parents` / `contains` 与 `org.jsoup.*` / `Packages.org.jsoup.*` 别名；`for..in` 只遍历列表下标；JSON 模式的 `java.getElements` 返回对象；`@js:` / `<js>` 规则末尾的 `##正则##替换` 作用于脚本结果（`AnalyzeRule.kt:690-703`；切分与 Swift `legadoSplitJavaScriptReplace` 逐字符一致：忽略字符串 / 模板（含 `${}` 嵌套）/ 正则字面量与注释里的 `##`）；卷章节正文为空仍算通过（`CheckSourceService.kt:211-215`、`BookContent.kt:149`）；不再从规则文本静态判定“需要交互”。
- R158 对齐（余下的规则类缺口）：JS 以不执行的 `if` / `for` / `switch` / `try` 结尾且 `result` 未变、脚本没抛异常时，取未变的 `result`（Rhino 的 ES5 完成值；App `JSEngine` 对空脚本值回退全局 `result`，抛异常的脚本仍保留 `!= input` 守卫，只写 `{{java.get("k")}}` 这种返回空串的脚本仍得空）；searchUrl 以 `<js>…</js>` 开头、后面跟着 URL 文本时 JS 值被后面的文本取代、`{{key}}` 之后再求值（Legado `AnalyzeUrl.analyzeJs`，App `legadoAnalyzeUrlRule`）；`Array.prototype.toArray` 不可枚举；jsLib 顶层 `let d` 与规则脚本 `var d` 不再冲突（函数作用域直接 eval，对应 App 的 `hoistTopLevelLetConstToVar`）；又长又几乎全是非 ASCII 字符、没有字面 `java.` 的混淆脚本走 Node（sample-u 的 `HMacBase64` 防篡改）；搜索项的 `kind` / `lastChapter` / `intro` / `coverUrl` 经 `__book_*` 保留键与快速扫描种子的 `bookState` 带到详情 / 目录阶段；搜索 / 探索列表为空且没有 `bookUrlPattern` 时按 `ruleBookInfo` 把响应当详情页（Legado `BookList.getInfoItem`，App `extractSearchBookFromDetailRules`，详情规则里 `@put` 的变量一并带走）；`ruleSearch` / `ruleBookInfo` 的 `init` 是单个 `<js>` / `@js:` 时取脚本返回的整串（App `evaluateToArray` 对字符串结果返回 `[s]`），不再被切成第一行；Jsoup 文本规范化只折叠空格 / `	` / `
` / `` / `
` / U+00A0（不含全角空格 U+3000 等，段首的全角缩进保留；`text()` 忽略注释；`:matchesOwn` 用 `ownText()`：直接文本节点无分隔符相连）；`@` 链的第一段 / 中间段永远是 Jsoup `select`（`title@ownText` 取 `<title>`，只有最后一段才可能是结果属性名，`div@title` 是 title 属性，单独一个 `title` 是当前元素的属性；App `RuleType.isSelectorLikeSegment` 只问最后一段，`parseSingle` 把其余规则全交给 AnalyzeByJSoup）；`java.ajax` 的选项接受宽松 JSON（裸键、单引号、尾逗号）；Jsoup `:matches(regex)` / `:matchesOwn(regex)`（SwiftSoup 2.9.6 `QueryParser` 支持；`:matches` 对 `text()`，`:matchesOwn` 对 `ownText()`，空白折叠、块级元素间补空格、忽略注释）；`java.setContent` 之后无参的 `java.getString` / `getStringList` / `getElements` 读新内容；QuickJS 重放预算 6 秒→15 秒、Node 子进程超时 4 秒→15 秒（都是 App 批量验证的单源总超时 `bulkTimeoutCeiling`，并仍被单源剩余预算截断；做对拍 / 复验时请让校验的单源超时也与 App 一致：书源 ≥100 个时 15 秒、更少时 20 秒，见 `BookSourceValidator.swift` 1123-1133，这里只做说明，不改工作流默认值）。`java.getElement("$.x")` 在 JSON 模式返回整个值（`js_get_element_json_whole_value`；`getObject` = `ctx.read(rule)`：数组路径是整个数组，不定路径是全部命中组成的数组，不再取第一行）；目录样本在 16 章窗口之后对同一页剩余行只求 chapterUrl 规则并把它们当作“更后面的重复”（`content_sample_dedups_whole_toc_page`；Legado `BookChapterList.kt:114-125`，App `collectWindowOverflowChapterURLs`：chapterUrl 规则含 JS 或内联脚本 `{{java…}}`、没有 chapterList 规则、倒序目录时不扫描，不发请求；最多扫描前 5000 行、3 秒（每 64 行检查一次），超限时保留已收集的集合；跳过冗余 JSON digest 行、含 `option@` / `@put` / `@get` 的 url、不可用的页面 url，名称规则不含 JS 时跳过空标题行，卷行 / 音频行没有 url 时跳过）；整页窗口行都在后面重复时按“没有可用章节”失败；裸 `"RSA"` 公钥解密 PKCS1 失败时改按 NoPadding 并丢弃前导 0（`rsa_bare_public_decrypt_no_padding`；hutool / `JsEncodeUtils.kt:77`）；jsLib 与规则脚本里函数体最外层与形参同名的 `let` / `const` 关键字换成 `var`（等价于赋值，同条声明的其他声明符仍是函数局部变量；`js_param_redeclare_relaxed`）与 `Packages.cn.hutool.core.codec.Base64`（`js_hutool_base64_shim`）；`Packages.io.legado.app.help.http.StrResponse(url 或响应对象, body)` 与 JSON 对象 `result.get(key)`（`js_str_response_shim`、`js_json_object_result_get`）；`java.setContent` 只换隐式内容、不改 `result` / `src`（`set_content_keeps_result_binding`，`AnalyzeRule.kt:84-96`）；JSONPath `$..[?(filter)]` 深度扫描返回所有通过过滤的对象（`jsonpath_deep_scan_filter`）；搜索响应地址与请求只差 URL 片段或百分号编码时不算重定向（`redirect_guard_ignores_url_fragment`）。
- R159 对齐（余下的规则类缺口）：URL 选项 `{"js": …}` 里的 `java.url` 是正在构造的绝对请求 URL、`java.headerMap` 是可写的请求头表（`put` / `putAll` / `get` / `remove` / `containsKey`，头名不区分大小写、`put` 覆盖原名并返回旧值、`remove` 返回被删的值，与 App `_readoriHeaderMap` 一致；写入进入这次请求的 headers，被 `remove` 的源头也从最终请求里删掉；脚本抛错时不残留中间变量；Legado `AnalyzeUrl.kt:218`、`:246-249`、`:348-360`；sample-h 的 `java.headerMap.put('Cookie', …)`；`js_option_java_url_header_map`）；Java 字符串方法 `"abc".length()` 返回长度，属性 `.length` 不变（与 App `rewritingJavaStringLengthCalls` 同法：代码里的成员调用 `.length()` 改写为 `.__readoriJavaLength()`，字符串 / 注释 / 正则字面量不动、模板字符串 `${}` 里的代码照改，jsLib 与被 `eval` 的 `bookSourceComment` 同样处理；`Object.prototype` 上不可枚举的 `__readoriJavaLength` 先调对象自己的 `length()` 方法（文件代理、jsLib 栈 / 队列类），字符串返回长度，其余照旧抛错，QuickJS 与 node 路径都安装；mysignal；`js_string_length_method`）；`Elements.remove(int)` 按 Java `List.remove(int)` 把该下标的元素移出列表并返回它（越界抛异常，DOM 不动），无参 `remove()` 仍是 DOM 移除，另有 `subList(a, b).clear()`（下标按 App 夹取；`subList` 与这些辅助方法同样只在该开关下存在）（sample-aa；`js_elements_remove_by_index`）；原始字符串以 `<?xml` 开头（不区分大小写，不去空白 / BOM，Legado `AnalyzeByJSoup.kt:31`）的内容给 CSS / Jsoup 规则用 XML 解析，RSS 的 `<link>url</link>` 保留文本；从 XML 文档取出的列表项仍是纯 outerHtml 字符串（JS / 正则的 `result` 看到的就是它，不注入声明），验证器另行记住这些字符串（每个书源开始时清空，单项超过 256 KB 或超过 4096 项不登记，同 App 的上限），字段规则再解析它们时继续按 XML 处理（Legado `AnalyzeByJSoup.kt:25-38`；sample-aj；`xml_prefix_uses_xml_parser`）；XPath 谓词里的 JsoupXpath 字符串运算符 `^=` `$=` `*=` `~=` `!~`（两侧取字符串值，空节点集为空串，所以 sample-ab 的 `li[class^=list]` 匹配全部 `li`；`~=` / `!~` 用 EXSLT `re:test`，正则非法时为假而不抛错；只在运算符位置识别 `*=`，`[*='x']` 仍是通配符，`@*='x'` 不产生非法 XPath；`xpath_string_operators`）；目录里原始（绝对化之前）url 以标题开头的卷行不作为正文样本（Legado `isVolume && url.startsWith(title)`；sample-c；`toc_volume_raw_url_title_prefix_filter`）；`_readoriJsoupElement` 的 `_parent` 不可枚举（沿用 `js_list_helpers_non_enumerable`，否则 98 个元素的列表 JSON 序列化把整张父表重复一遍，超过 2 秒 / 32 MB 而被当成空串）：正文翻页在遇到下一章 URL 时停止（比较用 App `normalizedBookCandidateURLForComparison`：去 URL 选项、去片段、去末尾 `/`、转小写；规则给出的 `nextContentUrl` 只有恰好一条时才按边界处理；Legado `BookContent.kt:50-55` / `:87-91`，`CheckSourceService.kt:218` 传 `toc[1].url ?: toc.first().url`，App `isNextChapterContentBoundary`；sample-ac 的 `166_1.html` → `166_2.html` 同数字主干，旧的主干启发式看不出），并把 `nextChapterUrl` 绑定为 JS 全局（Legado `AnalyzeRule.kt:786`，App `JSEngine.swift:2826`）；单次请求超时 `REQUEST_TIMEOUT` 保持 20 秒；发现阶段失败时只记录发现开始之后的传输层网络错误（tls / 超时 / dns / 连接被拒 / 连接重置 / 连接失败 / 重定向过多，不含 `http 404` 这类探测，sample-b 的发现 GET 先 404 再 POST），sample-s 的 TLS 过期证书因此归为 `network error: tls`（对拍里是 legadoInsecureTls），失效分组仍是「发现失效」；报告条目带 `bookSourceType`（解析对非数字 / 异常取值安全地当作 0；sample-p 这类 file 源在对拍里始终归 unsupportedSourceType）；搜索 / 发现返回零结果且 HTML 页面同时是拦截 / 错误页（挑战标记、http 错误页信号或 404 类标记）和含反爬 / 限频关键词（`系统限制的搜索`、`搜索时间间隔`、`请求过于频繁`、`请稍后再试` 等，词表与 App `containsSearchBlockingPageSignals` / `containsAntiBotOrRateLimitSignals` 相同，无额外词、无页面大小限制；`BookSourceEngine.swift:867-876`）时失败原因为 `network error: rate limited`，不重试，状态按关键词重置；已按浏览器挑战归类的 http 错误页仍走挑战路径；`java.t2s` / `java.s2t` 一次正则替换代替逐字符拼接（sample-o 262 KB 页面 4 秒 → 0.06 秒，超过 QuickJS 的 2 秒限制时脚本被中断、结果被当成空串），输出与旧的逐字符映射逐字节相同；sample-aa 目录：`[attr~=regex]` 的取值按括号深度、反斜杠和引号扫描（`a[href~=chapter[/_-]?list]`），soupsieve 不支持的复杂 `:has(div + div)` 参数包进 `:is()`。

## 生成独立 EXE

在联网的 Windows 电脑上运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1
```

脚本会创建本目录 `.venv`、安装依赖和 PyInstaller，生成：

- `dist/ReadoriSourceValidator.exe`：图形界面；
- `dist/ReadoriSourceValidatorCLI.exe`：命令行版本。

程序图标在 `assets/readori-icon.ico` / `readori-icon.png`（取自 App 图标）：两个 EXE 的文件图标来自 `.ico`，GUI 打包时再把 `assets/` 一并放进单文件包，窗口 / 任务栏图标运行时从那里读取；控制台页面的 favicon 是 `cloudflare/public/favicon.png`。

两个 EXE 需要放在同一目录。双击 `ReadoriSourceValidator.exe` 不会显示 CMD 窗口。首次构建需要下载 Python 包；没有网络时可先使用已有虚拟环境运行源码版。

## GitHub Actions 自动构建与 Releases

仓库工作流 `.github/workflows/build-windows-source-validator.yml` 仅支持 Actions 页面手动运行，不会因分支推送、Pull Request 或标签推送自动执行；每次运行都会编译 Windows x64 GUI/CLI EXE。勾选 `publish_release` 后，ZIP 和 `SHA256SUMS.txt` 会上传到 GitHub Release；Release 资产不会按 30 天自动过期，只有手动删除 Release 或资产后才会消失。单独的 Actions 构建附件仍受仓库的 Artifact 保留策略管理。

发布示例：

```powershell
git tag source-validator-v1.0.0
git push origin source-validator-v1.0.0
```

然后在 GitHub Actions 中选择 `Build Windows Source Validator` 并运行。`publish_release` 默认开启：选择已有的 `source-validator-v*` 标签会更新该 Release；从分支运行且不填写 `release_tag` 时，会自动生成 `source-validator-v0.0.<运行编号>` 并发布到当前提交。填写 `release_tag` 可指定一个已有或待创建的 `source-validator-v*` 标签；仅需要构建附件时才取消勾选 `publish_release`。

Release ZIP 内含 `ReadoriSourceValidator.exe`、`ReadoriSourceValidatorCLI.exe`、README 和运行依赖清单；不包含书源数据、Cookie 或其他用户文件。

## 服务器验证服务

服务器版位于 `server/`，网页只负责提交任务和读取进度，实际请求与 Legado 规则解析在后台 worker 执行。它使用 SQLite WAL 保存去重结果、四阶段检查点、事件日志和可恢复任务，并提供每域名并发限制和瞬时网络失败重试，判定与命令行、图形界面相同；Cloudflare 控制台要求填写访问令牌（见下文“安全与部署”），服务器 API key 只保存在 Worker secret 里：

```powershell
python -m pip install -r .\server\requirements.txt
$env:READORI_VALIDATOR_API_KEY = "change-this-key"
python -m server.source_validator_server --host 0.0.0.0 --port 8787
```

接口顺序为 `POST /v1/jobs` 或 `/v1/jobs/upload`、轮询 `/v1/jobs/{id}` 与 `/events`、按需 `/cancel`/`/resume`，最后从 `/result` 下载通过搜索→详情→目录→正文的书源。配置项、反向代理/TLS、部署隔离和抽样真机复测要求见 [`server/README.md`](server/README.md)。

### Cloudflare Pages/Worker + AMD Micro server-only

`cloudflare/` 提供静态控制台和到 AMD Micro FastAPI 的 HTTPS 反向代理。Worker 不再绑定或调用 D1、R2、Queue；任务状态、输入、结果和检查点全部保存在 AMD Micro 的 SQLite/文件系统。AMD Micro 直接运行 `python -m server.source_validator_server`，画像固定 `workers=1`、每域名并发 1、最多两轮稳定性复测，避免 1GB 内存被浏览器参数压垮。部署、服务器 token、TLS、systemd 和公网限流见 [`cloudflare/README.md`](cloudflare/README.md)。

专用部署仓库 `readori/test-env-setup` 的 `deploy-readori-source-validator-cloudflare.yml` 仅手动触发，并从 `readori/readori-CheckSources` 拉取源代码后执行 Cloudflare dry-run/部署；服务器端可直接运行 [`server/install_amd_micro.sh`](server/install_amd_micro.sh) 完成 AMD Micro 的一键安装配置。

## 参数建议

- 最快首轮筛选：`--quick-timeout 8 --rounds 1 --min-pass-rounds 1`。
- 稳定复测：只对首次完整验证通过的源运行 `--rounds 3 --min-pass-rounds 2`；后续复测会重新执行搜索、详情、目录、正文。每轮只复测上一轮通过的源，所以 `--min-pass-rounds` 小于 `--rounds` 时的含义是“连续通过前 N 轮即可交付，之后的复测失败不再扣除”；中途失败的源不会再复测，也不会因为之后“恢复”而被计入。
- 搜索关键词与 App 一致（R147、R340）：先搜一个词，`ruleSearch.checkKeyWord` 非空白时原样使用，否则用 App 默认词“我的”；搜索正常但 0 本时，换“斗罗大陆”（原来就是它则换“凡人修仙传”）再搜一次，剩下的时间不到一半就不换。换词才搜到的写在 `searchKeyword` / `searchNote`，修复后的复查接着用那个词。搜索那本书的正文取到之后，只要 `exploreUrl` 有分类链接，发现页也会检查（没有书是 `发现失效`，原因 `explore failed`，书源仍可以阅读）；没有搜索、只有发现的源由发现页单独判定；分类列表里没有任何链接只是 App 的信息标签 `发现规则为空`，不算失败。
- 发现候选的深度校验（R151，对齐 App `validateCandidate`）：搜索和发现都给出书时，发现页第一本书也要走详情 → 首个目录页 → 首章正文（与搜索候选同一套逻辑），任一失败记 `readable`：详情失败 `explore detail failed`（`发现失效`）、目录为空 `explore toc failed`（`发现目录失效`）、正文为空 `explore content failed`（`发现正文失效`）；明细 `stages` 仍描述搜索候选，发现候选结果在 `exploreCandidate`（`stages` / `failureReason` / `detailBookName` / `firstChapterTitle` / `contentPreviewChars`）。发现书与搜索书是同一本（URL 部分去空白、不分大小写、忽略 `,{options}`）时复用搜索结果，`exploreCandidate.reused` 为 true，不再多发请求。每个同时有搜索和发现的书源因此多约 3 个请求。
- 发现链接构建完仍是 `@js:` / `<js>…</js>` 时（App `explore()` 的 `isJsExplore`）本地执行脚本、不发网络请求，脚本输出当作发现页内容；脚本抛错时原因记 `js失效`。发现页内容是 JSONP（`callback({…})`）时先解包再解析书单。
- 同站同书的多个通过变体聚合时，优先保留各阶段都真实通过、首章正文更完整、目录章节更多的变体（再按原有评分与响应时间）。
- 无进度超时（idle timeout）后仍在运行的线程不会被强杀；它们计入后续阶段的并发预算（下一阶段会先等待一小段时间，再按剩余名额启动 worker），报告 `summary.abandonedWorkers` / `abandonedWorkersStillRunning` 记录被放弃的 worker 数。
- 判定路径上被吞掉的异常（请求重试、规则求值、loginCheckJs 结果、CSS / XPath / JSONPath 解析等）会写入明细 `debugErrors`（最多 20 条，每条截断），只用于诊断，不改变判定。
- `--pipeline legacy` 可临时回退到旧版完整轮次调度，便于结果对比；它没有超时复查，结论不保证与 App 一致。
- `--workers` 不宜盲目增大；建议先使用 8–20，并观察目标站点是否限流。
- `--source-timeout 0` 表示不限制，不建议对大批源使用。

报告中的结果应区分：通过、规则/网络失败、超时、需要交互、WebView/付费内容和环境错误。验证码、登录、Cloudflare、付费章节等需要人工操作的来源不会被工具伪报为通过。

## 依赖和安全边界

运行依赖见 `requirements-validate-sources.txt`。QuickJS、Node.js、py7zr、rarfile 和 cryptography 用于增强兼容性；缺失时对应能力会降级或标记失败。RAR 解包通常还需要系统安装 7-Zip/UnRAR。

书源内嵌 JavaScript 属于不可信输入。服务器部署时应放在隔离容器、限制 CPU/内存/网络和文件访问，禁止把 Cookie、API Key 等秘密写入报告或日志。

### 安全与部署（R145a）

- Cloudflare Worker 对除 `/api/healthz` 以外的所有 `/api/*` 接口要求 `Authorization: Bearer <READORI_VALIDATOR_ACCESS_TOKEN>`；只有鉴权通过才会给转发请求注入服务器 token。Worker 未配置该 secret 时返回 503（fail closed）。上线前必须先 `wrangler secret put READORI_VALIDATOR_ACCESS_TOKEN`，并在 GitHub 的 production 环境配置同名 secret（手动 workflow 才会部署，见 `cloudflare/README.md`）。
- 服务器 `input_path` 永远限定在 `READORI_VALIDATOR_INPUT_ROOT`；未设置时为服务数据目录（SQLite 所在目录）下的 `inputs/` 子目录，`..` 与符号链接都会按真实位置判定。
- 服务器拒绝首个请求地址落在私网 / 回环 / 链路本地 / 云元数据地址的书源（解析 DNS 后检查所有地址）；本地开发需要访问 127.0.0.1 夹具时设置 `READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK=1`。`validator/net_guard.py` 是可复用的纯函数模块（`is_public_address` / `check_url_allowed`）。验证引擎自己发出的请求见下一小节（R145b）。
- 书源 JS 在 Node `vm` 中执行；R145b 起外层加了 Node 权限模型等多道防线（见下一小节），但 `vm` 本身仍不是安全边界，服务器部署仍应叠加隔离（低权限用户、systemd 限制、无内网出口）。

### 引擎网络过滤与 Node 沙箱（R145b）

- 引擎内所有出站请求（`fetch_text` / `fetch_bytes`、JS `java.ajax` / `connect` / `get` / `post` / `webView` 等经 Python 桥发出的请求、JS 请求日志重放）都经过 `net_guard.GuardedSession`：请求发出前检查目标，**重定向的每一跳**都重新检查（requests 每一跳都会重新进入适配器），被拒绝时不发请求，`failureReason` 为 `network error: blocked: non-public address`，`detail.networkError.category` 为 `blocked: non-public address`。连接直接拨向「检查时解析出的、已验证为公网」的地址（Host 头 / TLS 主机名不变），因此检查与连接之间没有再次解析的窗口（DNS 重绑定）；经 HTTP 代理访问时由代理解析，只能检查解析结果。
- 策略：命令行 / GUI 默认**允许**私网（本机运行时书源可能在局域网，App 同样能访问）；`--block-private-network` 禁止。服务器每个任务都在 `network_policy_scope(False)` 内运行，进程默认也设为禁止，只有 `READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK=1` 才放开。代码里用 `validator.set_network_policy(bool)`（进程默认）或 `network_policy_scope(bool)`（上下文；新线程需 `copy_context().run` 绑定）。
- Node 子进程：环境变量只保留 `PATH`、`SYSTEMROOT` 等启动必需项（不继承服务器 token / API key，`NODE_OPTIONS` 也不继承）；Node >= 23.5（本机 v24 已验证）加 `--permission` 且不授予 fs 写 / `child_process` / worker / addon，fs 读只开放运行器脚本所在的私有临时目录；旧版本 Node 不支持时降级并向 stderr 警告一次，仅剩环境变量最小化与运行器内的加固。
- 运行器在执行书源代码前去掉宿主域的逃逸入口：宿主 `Function.prototype.constructor`（`constructor.constructor('return process')()`）、`process`、`require`、`console`、`fetch`、`WebSocket`、`Error.prepareStackTrace` 等。Node 权限模型不限制网络，所以这一步同时堵住逃逸后直连内网。
- 残余风险：`vm` 与宿主共用同一进程与 V8 堆，未知的 V8 / Node 逃逸仍可能执行任意 JS（但无 fs 写 / 子进程 / 环境变量，网络入口已移除）；Node 子进程仍可使用本机 CPU / 内存（每次有超时）；`--block-private-network` 之外的 DNS 解析发生在本机解析器，需要出口防火墙作为最后一道防线。

## 书源工作台（R146）

单个书源的编辑、单步调试、修复建议和修复前后对比。批量验证的参数和行为不变；工作台有三个入口，共用同一套引擎（`validator/debug_engine.py` 等），调试走的链路与批量验证一致，只是开着跟踪。

### 命令行子命令

第一个参数是子命令时进入工作台；否则仍是批量验证（批量参数都以 `--` 开头）。`<file>` 是书源 JSON / JSON5；文件里有多条书源时用 `--source URL|名称`（先精确 URL → 规范化 URL → 精确名称 → 名称子串，歧义会列出候选并退出 2）或 `--index N`（从 0 开始）。`--jsonl` 每行输出一个 JSON 事件；`--json` 结束时输出摘要 JSON（单独使用时日志改走 stderr）；`--block-private-network` 拒绝私网地址（默认允许，方便调试本机站点）。

| 子命令 | 用途 | 示例 |
|---|---|---|
| `debug` | Legado / App 风格单步调试；`--key` 缺省 = 完整校验，`关键词` / `标题::发现URL` / `详情URL` / `++目录URL` / `--正文URL`；`--step`（终端里在选书 / 选章处暂停）、`--pick-book N`、`--pick-chapter N`、`--timeout 60`、`--save-raw DIR` | `source_validator_cli.py debug sources.json --source 灯塔书屋 --key "++https://x/book/1/"` |
| `test-rule` | 在保存的响应上重放一条规则：`--field ruleSearch.name`、`--rule R`（缺省用书源里的）、`--body-file F`（`-` = stdin）或 `--raw DIR [--raw-id N]`（`debug --save-raw` 的目录）、`--base-url`、`--item N`、`--online`（允许规则内 JS 联网，默认离线） | `source_validator_cli.py test-rule sources.json --field ruleToc.chapterList --raw raw/` |
| `fix` | 调试 → 建议 → 预览 → 应用 → 导出：`--apply F5,F7` / `--apply-safe`（全部离线且预览通过的）、`--online-preview`、`--revalidate`、`--keep-source-url`、`--out`、`--report`、`--dry-run`（不写任何文件） | `source_validator_cli.py fix sources.json --source 灯塔书屋 --apply-safe --revalidate --out fixed.json --report fix-report.json` |
| `validate-one` | 按批量流水线（快速扫描 → 完整验证 → 稳定复测）校验一个书源：`--quick-timeout 8 --rounds 1`、`--trace`（打印事件） | `source_validator_cli.py validate-one sources.json --index 3 --trace` |
| `export` | 导出书源；`--from-report fix-report.json` 把报告里的改动应用到对应书源（按 `originalBookSourceUrl` 匹配），`--only-changed`、`--only-passed`（含可以阅读但发现失效的，加 `--exclude-readable` 去掉）、`--keep-source-url`、`--out` | `source_validator_cli.py export sources.json --from-report fix-report.json --only-changed --out fixed.json` |
| `rpc` | stdin / stdout JSON-lines 服务，仅供桌面工作台使用 | |

退出码：0 通过（含可以阅读但发现失效）/ 规则有结果；1 书源失效或规则结果为空；2 用法或输入错误；3 需要登录 / 验证；4 超时；130 Ctrl+C。

- `fix` 只导出被选中的那一条书源（`<输入>.fixed.json`，或 `--out`）；修复报告 `fix-report.json`（`readori.fix-report/1`）记录每处改动的路径、旧值、新值、原因和修复前后结论。修复过的书源会写入 `// Fixed: <洛杉矶时间> <建议代码>: <原因>` 注释和 `lastUpdateTime`；不会写验证标签。
- 域名迁移（F1）默认连 `bookSourceUrl` 一起改（它是书源在 App 里的主键，导入后会成为新书源、旧源仍保留；报告里的 `originalBookSourceUrl` 记着旧值）。不想改主键就加 `--keep-source-url`。
- `--apply` 指定的建议只有在预览通过（或联网类建议未被预览否决）时才会应用；被拒绝的会列出原因。
- 日志和时间一律使用洛杉矶时区（夏令时由系统时区库处理）。

### 桌面工作台

批量验证器窗口的「书源工作台…」按钮会打开工作台窗口（单例；批量验证运行时也能用）。左：书源列表（名称 / 上次结论 / 耗时，可过滤，导入 / 导出已修改）；中：按 Legado 编辑器分组的字段（基本 / 搜索 / 发现 / 详情 / 目录 / 正文 / JSON），每个规则字段有提示文案和「▶」单字段测试，工具条有撤销 / 重做 / 还原；右：日志、原始响应、规则测试、建议（预览 / 应用）、差异、对比、帮助。顶栏是调试 key 输入和芯片（校验关键字 / 系统 / 发现 / 详情 / ++目录 / --正文）、调试 / 单步 / 停止、校验此源、修复前后对比。

新版窗口的书源列表底部有「编辑分组」：列出已导入书源的全部分组和书源数，可一次改多个名字、合并、查找替换、移除（两个名字可以互换）；书源带有 App 的 `customTag` 时同一窗口多一节「标签」。改动先是草稿，「保存」才一次改到书源上，之后和其他修改一样逐条撤销、用「导出改动」写成文件，原文件不动。校验写入的状态分组（含「失效」、「校验超时」等）只能移除；移除校验写入的标签时会同时清掉校验分组和错误备注，和 App 一样。旧版窗口没有这个功能。

工作台自己不加载校验器：它启动一个常驻子进程 `ReadoriSourceValidatorCLI.exe rpc`（开发时是 `python -u source_validator_cli.py rpc`），UI 线程只写请求，后台线程读响应并经 `after()` 回到 UI 线程。「停止」先发取消请求，3 秒内没有结束就强制结束并重启子进程（已编辑的书源会自动恢复）。`python workbench_gui.py --self-test` 可在没有窗口的情况下检查控件树。

## 修复书源（新版窗口）

结果页和从历史打开的报告里有「修复书源」按钮，没通过的展开后有「修复这一个」。确认卡按原因分组列出会做什么、哪些不处理。超时、连接中断、5xx 先放慢重测一次；规则类失败只应用把握足够的修复建议；改好的书源必须完整检查通过才算修好。网站直接断开连接或只回空响应、书源又没写 `User-Agent` 时，会试一次手机版浏览器标识（R340）：完整通过、并且用原来的标识再测仍被断开，才在请求头里加这一项；任何一步遇到人机验证、登录、限流、付费、拦截页或 403、5xx 等拒绝，都不换标识。可以阅读、只有发现失效的先再试一次发现，还不行就只改发现的规则，搜索和阅读的规则不动；没修好时结论不变。

修好的书源（以及你勾选「替换原来的」的部分可用书源）会自动写回原来选的书源文件，取消勾选则还原那一条；只是重测通过、内容没变的不写。第一次写之前在原文件旁边备份成 `<原名>.修复前备份_<时间>.json`（选的是文件夹时，改到哪个文件就备份哪个；备份不会被当作书源读入），备份失败就不写。写的时候逐条比对：期间你改过或删掉的书源不会覆盖，其余记录逐字节不变。原文件被占用或只读时点「重试保存」补写；「恢复修复前的文件」只还原本次写过的书源。恢复没做完时会说明，并可点「重试恢复」。同一个文件同时只有一个修复能写。原文件不是标准 JSON 时不自动覆盖，用「另存为」。要恢复的文件已经删掉时可以点「不再恢复」。以前的修复记录不写原文件，只能另存。

结果另写在本次结果文件夹旁的 `repair_<时间>`：`original_sources.json`（原样备份，开始前先写好）、`repaired_sources.json`、`merged_sources.json`（只替换修好的记录，其余逐字节不变）、`repair_report.json`（不含 Cookie、令牌）。另有 `input_snapshot.json`、`candidates.json` 供继续时使用。停止或异常退出后，从历史里打开可以继续。

## 规则生成（R326）

给一个网址，自动做出 Readori 能用的书源，并在真实网站上把「搜索 / 发现 → 详情 → 目录 → 正文」走一遍。不需要 AI 接口，也不需要任何密钥；只用已有的依赖。实现：`validator/source_maker.py`。

这是一个**可选组件**，由这些文件组成：`validator/source_maker.py`（生成逻辑）、`validator/source_maker_paste.py`（粘贴的页面）、`validator/source_maker_edit.py`（修改规则：预览、候选、重新验证）、`validator/source_maker_cli.py`（`make` 子命令和 rpc 任务）、`ui/maker.js` / `ui/maker-edit.js` / `ui/maker.css`（新版窗口的生成页）、`workbench_maker_page.py`（工作台里的生成页）、`tests/maker_fixture_site.py` 与 `tests/test_source_maker*.py`（测试）。这些文件不在时，验证器、调试器和工作台照常工作，只是没有 `make` 子命令、生成页和入口按钮（按文件是否存在判断，不需要改别的文件）；文件在但导入失败（例如缺依赖）会直接报错，不会悄悄当成“没有这个功能”。

### 怎么用

- **图形界面**：新版窗口点左侧「规则生成」；旧版窗口点「规则生成…」（或在书源工作台左下角点「＋ 规则生成」）。贴入网址（首页、分类页、书籍页、章节页都可以）→「▶ 开始生成」。页面上会逐步显示：打开网站 / 找一本书 / 详情 / 目录 / 正文 / 发现 / 搜索 / 全链路验证，每一步是成功、部分还是没做成，以及取到的样例（点某一步可看它的样例）。做好的书源会自动放进左侧列表，中间的编辑区可以直接改规则、点「▶」单测、再点「校验此源」；也可以「复制书源 JSON」或「导出 JSON…」。放进左侧列表用的是系统临时目录里的一份工作副本（`readori-source-maker/made-*.json`），关闭工作台时删除，超过一天的旧副本下次生成时清掉；要留下书源请用「另存为」或「导出 JSON…」。
- **修改规则**（新版窗口）：结果卡下面按「搜索 / 发现 / 详情 / 目录 / 正文 / 基本」列出规则，改动马上用已经读到的网页重算，不访问网站；「候选」列出其它写法，每条都带实际取到的内容；可以逐项恢复、撤销和重做。改过之后显示「规则已改，尚未重新验证」，点「重新验证」走完整验证，通过才显示通过。换了搜索词、搜索地址或目录链接时，预览要点「重新试一次」读一页，计入请求次数。旧版窗口没有这一块：做好的书源直接进左侧列表；只做出一部分时点「打开工作台编辑」补齐。
- **粘贴页面代码**（新版窗口）：没法联网生成，或生成中途被登录、验证、限流拦下时，把浏览器里的页面代码连同网址贴进来（或选 / 拖入 .html、.txt 文件），一次最多 12 页。工具自动判断是搜索结果、分类、详情、目录还是正文，走同一套分析，不发出任何请求；状态是「未联网验证」，由你决定要不要联网验证。内容靠脚本加载的网页要在开发者工具「元素」里复制整页，「查看源代码」复制到的是空白壳页。粘贴的内容只留在内存里，不写盘；地址里像账号信息的参数不会写进规则。
- **命令行**：

```powershell
python .\source_validator_cli.py make <网址>
python .\source_validator_cli.py make <网址> --out my-source.json --report make-report.json
python .\source_validator_cli.py make <网址> --max-requests 30 --interval 1.5 --keyword 书名 --name 书源名
```

`--out` 缺省为当前目录下的 `<域名>.readori-source.json`（已有同名文件时改用 `-2`、`-3` …，不覆盖）；`--out` / `--report` 指定的文件已存在时在发出任何请求之前就报错，加 `--overwrite` 才覆盖；写不了文件按参数错误处理（退出码 2，报告仍会先打印出来）；`--report` 把完整结果（各步骤、每条规则的把握和依据、验证结果）写成 JSON；`--no-verify` 只分析不验证；`--json` / `--jsonl` 输出机器可读结果；`--quiet` 不打印过程。退出码：0 = 书源已生成且全链路验证通过；1 = 没做成或没通过验证；2 = 网址或参数不对；3 = 网站要验证码 / 登录 / 人机验证，或限制访问频率（HTTP 429）、拒绝访问（HTTP 401 / 403）——命令行没有浏览器窗口，无论发生在哪一步，整个任务立刻停下，不输出书源（图形界面见下文“由本人完成验证”）；130 = 中途停止。

### 它是怎么做的

1. 打开输入的网址，按网页声明的编码读取（UTF-8 / GBK / Big5 / Shift_JIS / EUC-KR 等；声明了工具不认识的编码就如实停下），识别页面类型（列表页、书籍页、章节页）；遇到验证、登录、脚本渲染的页面就停下。
2. 找一本真实存在的书：从列表里挑一条书籍链接，或者从章节页顺着「目录」链接回到书籍页。
3. 详情：优先用网页自带的书籍信息（`og:novel:*`、`og:title`、`itemprop`），其次是大标题和「作者：」这类文字。
4. 目录：找出同一本书的章节链接簇；能识别「最新章节」小块、倒序、分页、单独的目录页，以及整本书只有一个网页的站点。
5. 正文：取文字最集中、链接最少的区块（漫画站取图片最集中的区块）；识别一章分多页；两章里一模一样的行和常见的站点广告语写进净化规则。
6. 发现：导航里的分类链接，能翻页的带 `{{page}}`；找不到分类时用首页的书籍列表。
7. 搜索：网页上的搜索表单（GET / POST、隐藏字段、GBK 关键词）、OpenSearch 描述、JSON 搜索接口；用第 2 步那本书的书名去搜，结果里出现这本书才算数。
8. 每条规则都先用 Readori 的规则引擎在已抓到的页面上离线回放，取得到预期的值才采用；规则优先用固定的 id / class，尽量不用按位置数的选择器。
9. 最后对生成的书源做一次真实的全链路验证；没通过会换下一个候选规则再试，最多 3 次。

报告里每条规则都标了把握：**高** = 来自元数据或固定 id；**中** = 按 class 或文字；**低** = 按位置，网站改版容易失效。

### 边界（不会做的事）

- 不绕过验证码、登录、付费章节、Cloudflare 一类的人机验证。任何一步（包括最后的全链路验证）遇到验证码页、登录页、人机验证、HTTP 401 / 403：命令行和旧版窗口整个任务立刻停下（结果是「无法生成」，退出码 3）；新版窗口暂停，等本人处理（见下一节）。HTTP 429 在哪里都是停下。停下之后不再发出任何请求，也不会换一条规则重试。唯一的例外：网页本身能正常打开、只是搜索框要填验证码时，放弃搜索（不去猜别的搜索地址），继续做发现。
- 只访问输入的那个网站（同一主域名；`github.io`、`pages.dev`、`com.cn`、各省 `*.cn` 这类公共后缀下，不同的子域名算不同的网站；本机 / IP 地址要求主机和端口都相同）。每一次请求、每一跳重定向都在发出之前判断，不是这个网站的地址根本不会被请求——分析、规则回放、最后的全链路验证都一样。输入的网址如果跳到另一个网站，工具会说明跳去了哪里并停下，请直接输入新地址。站外的封面和正文图片不请求。
- 请求总数有上限（默认 40，最多 80，含最后的验证和每一跳重定向，失败的请求也算），两次请求之间有间隔（默认 0.8 秒），同一个页面只取一次，随时可以停止（等待间隔时点停止，下一个请求不会再发出）。
- 单个页面最多读 3 MB，超过就不读了并在结果里说明。
- 只生成 Readori 引擎支持的规则（CSS、JSONPath、`text.xxx@href`、`##` 净化、`{{key}}` / `{{page}}`），不生成 JS 规则，不处理需要 WebView 渲染的站点。
- 验证码页 / 登录页的判断只针对“门”：页面上要有读者看得见的验证提示和输入验证码的控件（或密码框），而且认不出正文、章节目录、书籍信息。小说正文里出现“验证码”三个字、章节下面带验证控件的评论表单、页眉里的登录框，都不算被拦。HTTP 429 / 401 / 403 不看页面内容，照样停。正常页面上也会出现的弱标记（Cloudflare 的 jsd 脚本、评论框里的验证组件）在 HTTP 200 时不算验证页。
- 搜索表单的地址、参数名或默认值里带脚本片段时，这个搜索整个不用，也不去猜别的搜索地址。
- 输入的网址里带 `@js:`、`{{ }}`、`<js>` 这类片段时，一开始就报错，不会发出任何请求。
- 网页内容不会变成可执行的规则：写进规则的每一段网页文字（地址、参数名和默认值、选择器里的 class / id、书源名、分类名、净化用的重复行）都先过同一个检查，带 `{{`、`}}`、`<js>`、`@js:`、`@put:`、`@get:`、`@webjs` 这类片段的候选直接丢弃，地址里零散的花括号、尖括号做百分号编码；规则交给引擎回放之前、书源输出之前再整体检查一遍，除了工具自己写的 `{{key}}` / `{{page}}` / `{{$.字段}}` 和请求选项之外出现可执行片段就拒绝输出。
- 支持文字站和图片（漫画）站；音频 / 视频站会明确提示做不了。
- 只在本机的图形界面和命令行里提供，没有接到服务器 API 和 Cloudflare 页面上。`--block-private-network` 可拒绝内网 / 回环地址。

### 由本人完成验证（新版窗口）

电脑走系统代理、PAC 或自动检测代理时，验证窗口不加内网主机名解析规则（否则代理自己的地址也会被拦）；这时网页请求仍按内网地址拦截，WebSocket 不受这组规则约束。只在提交搜索（POST）时出验证的网站，结果记为“部分完成”。

生成途中网站要求验证或登录时，任务暂停在那个请求上（「等你验证」），已完成的步骤保留。点「打开网页完成验证」会打开一个独立的浏览器窗口（私密资料，不带工具的任何接口），由你自己操作；工具不点击、不填写、不改浏览器标识。看到正常内容后回到主界面点「继续生成」：窗口隐藏，从被拦下的请求接着做，之后的请求都由这个窗口读取（每次一个文档、不运行脚本、不跟随重定向），请求上限、间隔、只访问同一网站、内网地址拦截、页面大小上限和停止照旧。关掉窗口或点停止就结束；同一处连续 3 次仍被拦也结束。Cookie 只在那个窗口里，任务结束连同临时资料一起删除。

这样做出的书源会多一段固定的 `loginCheckJs`（识别验证页 → 让用户完成 → 重新发原请求）和用 `java.getWebViewUA()` 的请求头，备注里写明“首次使用时按提示完成”。批量验证器会把这种书源判为需要用户操作。只有固定脚本认得出的验证（HTTP 403 / 503、Cloudflare 标记、标题写明安全 / 人机验证的页面）才写入这一段；返回 200 的登录页或验证码页、HTTP 401 在 App 里不会自动弹出：书源带上 `loginUrl`（当时被拦下的同站页面地址，不含账号或令牌参数），App 里出现「登录」入口；书源备注和结果里写明“先在 App 里点这个连接器的登录，再搜索”，结果记为“部分完成”。

### 做不成时怎么办

报告的「需要注意」会写出哪一步没做成和原因。常见情况：书的网址在各自作者 / 分类的目录下（认不出统一的书籍链接形状）、列表或目录由脚本加载、站点只提供整本下载。这时可以换一个入口再试（直接输入一本书的详情页地址通常最稳），或者把已生成的部分放进工作台手动补规则。

带有本页功能的版本，修复时还有第三步：从网站首页重新生成（仅文字 / 图片类型），保留原书源的地址、名称、分组、排序和启用状态；需要本人验证的书源先放进「等你验证」，由用户逐个打开网页完成。丢了搜索 / 发现、原书源带登录或解密的，默认不替换。

## Legado 实时对照（R153）

目标：量化「相对 Legado 的书源可用率」。对同一份书源包，在同一时段联网运行 **真正的 Legado 引擎** 与本目录的 Python 验证器（App 语义），输出对照报告：

```text
relativeRate = |Legado 通过（非空转）且 Readori 通过| / (|Legado 通过（非空转）| - |有意差异类|)        （目标 >= 95%；有意差异类 = `legadoInsecureTls` + `disabled` + `unsupportedSourceType`，见下）
```

目录 `legado_reference/`（随本目录一并镜像到 `readori-CheckSources`）：

| 文件 | 作用 |
|---|---|
| `kotlin/io/legado/app/readori/LegadoLiveSourceCheckTest.kt` | Robolectric JVM 测试：逐行移植 Legado `CheckSourceService.checkSource / doCheckSource / checkBook`（搜索 → 发现 → 详情 → 目录 → 正文，全部开关打开，关键字 `source.getCheckKeyword(CheckSource.keyword)`，默认超时 `CheckSource.timeout` = 180 s）；引擎调用（`WebBook.*Await`、书源分组辅助方法、`exploreKinds`）全部是未修改的 Legado 代码。成功判据与 Legado 相同：没有异常，且没有任何「xx失效 / 校验超时」分组 |
| `legado-live.init.gradle` | Gradle init 脚本：把 Robolectric 和上面的 Kotlin 目录加进 Legado `:app` 的单元测试源集，传系统属性，测试 JVM 堆 4g，关闭测试缓存，输出 stdout；**不修改 Legado 检出目录** |
| `run_legado_live_reference.py` | 包装脚本（Linux / Windows）：只在 `local.properties` 不存在时用 `ANDROID_HOME` / `ANDROID_SDK_ROOT` 写 `sdk.dir`（已存在则不读不改），运行 `gradlew --no-daemon -I legado-live.init.gradle :app:testAppReleaseUnitTest --tests io.legado.app.readori.LegadoLiveSourceCheckTest`，校验报告 JSON；`--dry-run` 只打印命令 |
| `prepare_sources.py` | 规范化书源包（数组 / `sources`、`bookSources`、`list`、`data` 包装 / 单对象；去 BOM；按 `bookSourceUrl` 去重；`--offset` / `--limit` 只在这里切一次），保证两个引擎看到完全相同的书源 |
| `compare_parity.py` | 读 Legado 报告和验证器报告，输出 `parity.json` / `parity.md`；`--sources`（缺省取 Legado 报告同目录的 `sources.json`）用验证器自己的 `group_sources` 还原分组，每个书源继承所在组代表的 Readori 结论 |
| `samples/smoke.json` | 5 个虚构书源（`example.test`，不联网），只说明格式、检查流程能跑通；真正对照请传自己的书源包 |

### 本机运行（需要 Android SDK + JDK 17）

```bash
python legado_reference/prepare_sources.py --input sources.json --output work/sources.json
python legado_reference/run_legado_live_reference.py --legado-root /path/to/legado \
    --sources work/sources.json --output work/legado_report.json --concurrency 8
python validator/validate_source_packages.py --input work/sources.json \
    --pipeline staged --report-path work/report.json --report-only --no-mirror
python legado_reference/compare_parity.py --legado work/legado_report.json \
    --readori work/report.json --output-dir work
```

要点：Legado 检出需是 `readori/legado`（`io.legado.app` 包，AGP 8.13 / Kotlin 2.3 / JDK 17）；Gradle 首次要下载依赖和 Robolectric 的 android-all jar；`--timeout N` 改每源超时秒数，`--build-root DIR` 把构建输出放到检出目录之外，`--variant AppDebug` 改测试变体（默认 `AppRelease`，避免 debug 日志把整页响应写进 Robolectric 的内存日志），`--no-android-resources` 是应用启动异常时的备用开关。包装脚本退出码：0 报告已生成；1 Gradle 失败（可能留有部分报告）；2 用法 / 环境错误；3 报告缺失。Legado 报告每 25 个源增量写一次（`partial: true`），整个任务超时也会保留已完成部分。

### GitHub Actions

工作流 `Readori Legado Reference`（文件 `docs/公开仓专用ci/readori-legado-reference.yml`，放进公开仓 `readori/test-env-setup` 的 `.github/workflows/`），仅手动触发，不需要任何 secret：检出 `readori/legado`（`legado_ref`）与 `readori/readori-CheckSources`（`main`），JDK 17（Temurin），ubuntu-latest 预装的 Android SDK，`prepare_sources.py` 规范化（`sources_url` 为 https 下载，否则用镜像仓内的 `sources_path`，默认冒烟样本），Legado 实时运行与验证器并行，`compare_parity.py` 出报告并追加到 `$GITHUB_STEP_SUMMARY`；`legado_report.json`、`report.json`、`parity.json`、`parity.md`、日志与 Gradle 测试报告作为 artifact 上传（`if: always()` 语义，14 天）。输入只经 `env:` 传入 shell 并先校验。

### 如何读 `parity.md`

- 顶部 **Relative rate (non-vacuous)** 是头条数字，目标 >= 95%，分子分母都不含「空转通过」，分母另外减去有意差异类（`legadoInsecureTls`：Readori 因证书校验失败；`disabled`：`enabled=false`，Legado 忽略该标志；`unsupportedSourceType`：`file` 类型书源（`bookSourceType=3`，验证器标「download-only source」）和正文规则为空的书源（标「content rule empty」），暂不支持；三者单独成行，`parity.json` 的 `counts.legadoOnlyExcludedClasses` 分别计数）：没有搜索地址且没有发现地址时，Legado 的 `doCheckSource` 什么都不检查就算通过，这类源不能当作 Legado 可用的证据。含空转的旧口径保留在表格 `Relative rate including vacuous Legado passes` 一行（`parity.json` 的 `relativeRateInclVacuous`）；`Relative rate excluding Readori timeout / network / missing` 是在头条口径上再排除站点抖动。
- 分组映射：验证器按「规范站点 + 规则指纹」去重，每组只报告一个代表（可能是和 Legado 所用不同的 URL 写法，例如 `#🎃` / `#♤yc` / 末尾 `/` / `http` 与 `https` 的差别）。`--sources` 给出准备好的书源包后，每个书源都映射到恰好一个 Readori 结论（`counts.readoriMapping`：`exact` / `group` / `relaxed` / `skipped` / `missing`）；验证器没有出报告项的组记为 `skipped:<原因>`（`validator-limit` = 验证器带了 `--limit`，`not-validated` = 报告里没有该组），不再计入 `missing`，也不算站点抖动。没有书源包时退回 URL / 宽松 URL 匹配，`parity.md` 顶部会有 WARNING。
- **Legado pass, Readori fail** 是工作清单：`rule` / `needsInteraction` 是引擎差距，优先处理；`network` / `timeout` / `missing` 多半是站点抖动，先重跑确认。`Legado stages` 形如 `S:ok E:- I:ok T:ok C:ok`（搜索 / 发现 / 详情 / 目录 / 正文；`-` = 未运行，`x` = 失败）。
- **Readori pass, Legado fail**：Legado 一侧的 `failureGroup`（`js失效` / `网站失效` / `校验超时`）和 `harnessSuspect`（`webview`、`android-resource`、`jvm-linkage`、`robolectric`）说明失败是书源本身还是 JVM 测试环境限制；声明了 WebView 的源在 Robolectric 里无法真正加载页面，会按超时算 Legado 失败。
- 报告里的书源名 / 错误文本来自不可信数据，已转义和截断，仅供阅读。

## 与 iOS 验证器的关系

本目录中的 Python 核心是服务器/Windows 侧验证实现；iOS 的 Swift 验证器仍负责 App 内的运行时语义和 UI。两者应通过固定 JSON/响应夹具做差异回归，不应直接复制 Swift 文件到 Windows。

## 当前限制

- 纯浏览器页面不能可靠地直接执行完整验证；浏览器应作为服务器任务控制台。
- 必须登录、验证码、WebView 或付费内容的来源只能得到“需要交互”状态。
- 本发行目录提供完整源码和构建脚本；实际在线验证结果取决于运行电脑的网络、DNS、TLS、IP 地域和目标站点状态。

## 许可

本工具以 [GNU General Public License v3.0](LICENSE)（GPL-3.0-only）发布，版权归 Readori 所有。可以自由使用、修改和分发；分发修改版时须同样以 GPL-3.0 公开源码，并保留版权与许可声明。许可只覆盖本工具，不包括 Readori App。第三方依赖按各自的许可使用。
