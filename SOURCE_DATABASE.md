# 在本机检索史料

[返回阅读首页](README.md)

阅读 Wiki 不需要数据库。要按书名、卷次或一段原文回查上下文，可以用这里的 Python 工具自行构建 SQLite 全文索引。仓库只提供[书目分层规则](tools/sources.yaml)、[建库脚本](tools/scripts/build_src_index.py)和[检索脚本](tools/scripts/search_src.py)，不附原始语料、补收文献或 `src.db`。

## 一键配置

语料来自[殆知阁 v20 修订版（data 分支）](https://github.com/daizhige-org/daizhigev20/tree/data)。自动下载固定在[已测试的版本 aa450557](https://github.com/daizhige-org/daizhigev20/tree/aa4505573e2ee426be2a4c5aac232839d4815f69)，以便不同时间安装的读者取得相同的目录结构。请先阅读上游对材料来源、版本和使用范围的说明。只阅读历史笔记可跳过整篇。

1. 准备 [Python](https://www.python.org/downloads/)（3.10 以上，建议 3.12）和 [Git](https://git-scm.com/downloads)（建议 2.36 以上）。首次自动下载需要联网。为全量安装预留至少 14 GiB，实际占用依语料和文件系统而异。
2. Windows 解压后双击根目录的 [setup-sources.cmd](setup-sources.cmd)。也可在项目根目录执行下列命令。macOS 和 Linux 可将 `python` 换成 `python3`。
3. 看到「配置完成」后，用下面的查询命令查看书目统计和《旧唐书》卷三。无需手工激活虚拟环境。

```bash
python setup_sources.py
python setup_sources.py --search --stats
python setup_sources.py --search --ref "旧唐书 3" --head 2
```

[配置程序](setup_sources.py)会检查 SQLite 的 FTS5 trigram 支持，在仓库外创建专用 Python 环境，安装列明版本的依赖，用 Git 稀疏检出史藏和儒藏。它先在临时目录建库，检验书目数量、两藏收录情况和全文检索，成功后再启用 `src.db`，并写入 `tools/sources.local.yaml`。本机路径和数据库不随项目提交。请保留终端窗口，等程序结束。

### 想先试读，或已经有原始材料？

| 需求 | 在仓库根目录运行 |
| --- | --- |
| 先只下载并测试《旧唐书》，预留 1 GiB | `python setup_sources.py --trial` |
| 复用本机已有的史藏、儒藏，跳过 Git 下载 | `python setup_sources.py --root "../daizhigev20"` |
| 选择空间足够的数据目录 | `python setup_sources.py --home "../history-data"` |
| 核对一段引文 | `python setup_sources.py --search --verify "凡百役之费一钱之敛"` |

默认数据目录是用户主目录下的 `history-sources`。`--home` 应指向仓库外的独立目录，后续查询可沿用同一参数，放在 `--search` 之前。试用模式生成独立的 `trial.db`，自动显示一段查询结果，保留正式配置。正式建库时去掉 `--trial`。

### 中断与重试

- 如果找不到 Python 或 Git，安装后重新打开终端。连接 GitHub 失败时，可以稍后重试，或在能访问上游的机器上准备好相同版本的目录，再用 `--root` 指定它。
- 如果目标数据库已存在，程序会检查它。已有本机配置或环境变量 `HISTORY_SOURCE_DB` 时，默认只读取书目统计。要改用其他材料，请先备份并检查本机配置，另选空目录。不要把试验库指向正在使用的正式库。
- 用 `--search` 时，其后的所有参数直接交给检索程序。例如 `python setup_sources.py --search --help` 可查看所有检索选项。
- 如需自行挑选书目、排查版本或调整数据库位置，继续阅读下面的手动配置步骤。自动安装成功后不用重复安装。

## 1. 手动准备材料与环境

请自行准备有权使用的殆知阁 v20 Markdown 语料。`root` 指向直接包含「史藏」「儒藏」的目录。工具按目录结构和文件名识别书目，不能直接读取 PDF、EPUB 或任意打包的纯文本。

```text
daizhigev20/
├── 史藏/
│   └── 正史/
│       └── 旧唐书/
│           └── … 各卷 Markdown 文件
└── 儒藏/
```

以下命令从项目根目录执行。建议使用 Python 3.12 和独立虚拟环境。Windows 若没有 `python` 命令，可用 `py -3`。先检查 Python 自带的 SQLite 能否创建 FTS5 trigram 全文索引，再安装依赖。

```bash
python -c "import sqlite3; sqlite3.connect(':memory:').execute('CREATE VIRTUAL TABLE t USING fts5(text, tokenize=trigram)')"
python -m pip install -r tools/requirements.txt
```

如果第一条命令报错，请换用带 FTS5 和 trigram 支持的 Python 环境。全量索引通常需要数 GB 空间，另留建库临时空间。一次参考构建收录 3037 部，数据库约 5.28 GB，实际结果取决于材料版本和目录结构。

## 2. 设置私人路径

复制[配置示例](tools/sources.local.example.yaml)为同目录的 `sources.local.yaml`。首次试建请指定一个全新的数据库文件。

```yaml
root: ~/history-sources/daizhigev20
db: ~/history-sources/index/trial.db
```

`~` 代表用户主目录。相对路径以配置文件所在目录为准。Windows 路径可使用正斜杠。也可以设置环境变量 `HISTORY_SOURCE_ROOT` 和 `HISTORY_SOURCE_DB`，它们分别优先于本地文件中的同名用途设置。

将底本和数据库放在 Wiki 仓库之外，数据库也须放在底本目录之外。不要提交本机配置。若已经有兼容索引，只需配置 `db`，直接跳到第 4 步。

## 3. 先试一部书

```bash
python -X utf8 tools/scripts/build_src_index.py --dry-run --only 旧唐书 --tier 1
python -X utf8 tools/scripts/build_src_index.py --only 旧唐书 --tier 1
python -X utf8 tools/scripts/search_src.py --stats
python -X utf8 tools/scripts/search_src.py --ref "旧唐书 3" --head 2
```

第一条只列书目。确认预检能找到预期版本，再执行第二条。最后两条应显示非零书目和卷内文字。若没有匹配书目，先检查 `root` 是否多套了一层目录，再核对 `sources.yaml` 中的 `pattern` 和 `depth`。

全量建库前，把 `db` 改为另一个未使用的文件名，例如 `~/history-sources/index/src.db`，再执行下列命令。

```bash
python -X utf8 tools/scripts/build_src_index.py --dry-run
python -X utf8 tools/scripts/build_src_index.py
```

普通建库遇到已有文件会停止。中断后，先选用新文件名重试，验证通过后再决定是否清理旧文件。`--keep` 会直接修改已有索引并替换匹配书目，试建和日常检索都无需使用。

## 4. 检索与核对

```bash
python -X utf8 tools/scripts/search_src.py --stats
python -X utf8 tools/scripts/search_src.py --book 旧唐书 "贞观元年"
python -X utf8 tools/scripts/search_src.py --ref "旧唐书 3"
python -X utf8 tools/scripts/search_src.py --verify "凡百役之费一钱之敛"
```

默认全文索引覆盖第一、二层书目。第三层书目可用 `--full` 扫描，耗时较长。检索时会处理繁简、空白和标点，显示「逐字一致」指规范化后的比对结果。引用前仍要核对书名、版本、卷次、上下文和异文。未命中也可能源于缺卷、切卷方式或版本差异。部分近代材料和诗文由其他来源补收，无法仅靠这份索引复核。
