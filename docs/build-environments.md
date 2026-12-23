# GKI 构建环境包与独立源码

完整源码 Release 继续使用原来的两个 `fetch_kernel_source*.sh`。以下工作流独立于完整包，不更新下载脚本或抢占 GitHub 的 Latest Release。

## 维护者：先发环境，再同步源码

1. 将工作流合入默认分支后，在 Actions 中选择 **GKI 构建环境包（不含 common）** → **Run workflow**。首轮推荐 `series=android16-6.12`、`patch=lts`。也可输入具体 AOSP manifest 月份，如 `2026-12`。这一步只接受 `workflow_dispatch`。
2. `series=all` 为 android12-5.10、android13-5.15、android14-6.1、android15-6.6、android16-6.12、android17-6.18 **每系列一个目标**。共用同一个 `patch`；推荐 `lts`，因为某一月份不一定在六个系列都存在。缺失 manifest 会报错，不会自动换月。先检查 `package`，再确认 `index` 成功。仅有分卷 Release 不代表已进入索引。
3. 选择 **每月同步内核源码目录 (common/)**，输入同样的 `series` 和 `patch` 补发源码。月度任务的 `patch=all` 表示该系列 `data/` 中所有日期和有记录的 LTS；`series=all` 选择所有系列。定时执行为每月 1 日 UTC 00:00，默认两项均为 `all`。月度流程最多读取一次小型环境索引，**不运行环境构建也不下载环境包**。
4. 检查实际生成的源码分支和 `source-metadata.json`。如果先发布了源码，之后才生成环境，可重新手动同步该目标以补充精确绑定。LTS 在两次运行之间可能前移，未匹配时不要推测环境 ID。

环境发布需要仓库允许 Actions 写 `contents`、创建 Release 及重命名稳定 Release 的附件，且 GitHub API 可返回附件 `digest`。源码推送优先使用已有 `SCRIPT_REPO_PAT`，缺省用 `github.token`，需要对目标分支有写权限。工作流在当前仓库发布。无需将令牌写入任何文件。

## 下载与校验（Linux）

固定索引：`https://github.com/404-GCross/GKI-Kernel-Source_Fetch/releases/download/gki-build-environments/environments.json`。每个分卷的地址是 `https://github.com/404-GCross/GKI-Kernel-Source_Fetch/releases/download/<release_tag>/<part.name>`。不要使用 `latest`、枚举所有 Release 或从 `data/` 拼环境 ID。

在本仓库根目录运行下面的示例，需 Bash、Git、curl、jq、Python 3.10+、GNU tar 和 zstd。示例使用实际存在且有精确绑定的源码分支；替换成所需目标。每次使用一个新目录。

```bash
set -euo pipefail
repo=https://github.com/404-GCross/GKI-Kernel-Source_Fetch
ref=android16-6.12-97-2026-12-common
work=$(mktemp -d)
mkdir "$work/env"
git clone --depth=1 --single-branch --branch "$ref" "$repo.git" "$work/env/common"
curl -fLsS --retry 3 "$repo/releases/download/gki-build-environments/environments.json" -o "$work/environments.json"
id=$(jq -er '.environment_id' "$work/env/common/source-metadata.json")
jq -e --arg id "$id" '.environments[] | select(.id==$id)' "$work/environments.json" > "$work/selected.json"
tag=$(jq -er '.release_tag' "$work/selected.json")
mapfile -t names < <(jq -r '.parts[].name' "$work/selected.json")
for name in "${names[@]}"; do
  curl -fLsS --retry 3 "$repo/releases/download/$tag/$name" -o "$work/$name"
done
python3 scripts/environment_release.py verify "$work" --id "$id"
(cd "$work" && cat -- "${names[@]}" | tar --zstd -xf - -C env)
jq -e --arg id "$id" '.schema_version==1 and .id==$id' "$work/env/environment.json"
(cd "$work/env" && jq -r '"\(.manifest_sha256)  manifest.lock.xml"' ../selected.json | sha256sum -c -)
echo "工作树：$work/env"
```

`verify` 按索引顺序流式检查每卷大小、每卷 SHA256 和拼接后完整压缩流的 SHA256。只有全部通过才解压。`archive` 是逻辑文件名，不需要另下载一份整包。解压后 `build/`、`prebuilts/`、`tools/` 等直接位于工作树根；源码只放在同级 `common/`。保留可执行位和相对符号链接，指向 `common/` 的链接可能在放入源码前暂时悬空。按 `build_system` 选择 `tools/bazel` 或 `build/build.sh`；环境检查并不等于完成内核编译。

## 接口 v1

- [environments.json](../tests/fixtures/environments.json)：根为 `schema_version: 1` 和 `environments` 数组。每项有 `id`、`android_version`、`kernel_version`、`manifest_branch`、`build_system`、`release_tag`、`archive`、`sha256` 和有序 `parts`。卷名从 `.part000` 开始，大小为字节整数，生产每卷至多 1800 MiB。摘要为 64 位小写十六进制。勿根据 ID 推断实际 tag。
- [environment.json](../tests/fixtures/environment.json)：包内根目录的环境描述，包含 `manifest`（`manifest.lock.xml`）、`manifest_sha256`、`dependency_sha256`、`layout`。`manifest_branch` 为首次生成该包的分支名。**同一 ID 可供多个月份复用**，索引扩展字段 `manifest_branches` 是当前有效的分支列表；旧 ID 可保留且列表为空。`source_commits` 映射有效分支到当时能确定的原始 AOSP SHA。旧版消费者可以忽略扩展字段。不要只按 `manifest_branch` 或系列选择第一个条目。
- [source-metadata.json](../tests/fixtures/source-metadata.json)：源码分支根目录的 `schema_version`、`android_version`、`kernel_version`、`sub_level`（实际数字字符串）、`os_patch_level`（`YYYY-MM` 或 `lts`）、`aosp_commit`、`manifest_branch`。`aosp_commit` 指向原始 `kernel/common`，不是 GitHub 快照 SHA。**仅当已发布索引有唯一有效分支映射且原始 SHA 相同**才写 `environment_id`。若缺失，可检查更新后的索引是否存在精确 `source_commits` 匹配；仍无匹配则手动核实依赖或使用完整包。不可仅凭月份、版本或 `lts` 判断兼容。

## 同步与发布规则

**源码。** `scripts/kernel_targets.py` 从 `data/android*/*.json` 生成矩阵，同一子版本的不同日期分别保留，相同记录去重，冲突数据报错。`X` 仅用于 LTS，最终版本读取 Makefile。新分支如 `android16-6.12-97-2026-12-common` 和 `android16-6.12-97-lts-common`。旧别名 `android16-6.12-97-common` 只由完整数据中同子版本的最新月份维护；若无任何固定月份占用，才允许 LTS 更新。旧别名与对应新分支原子推送。历史分支不删除。重跑较旧月份不抢占别名。

月度优先找正常分支，再找 `deprecated/`，最后读同名 `kernel/superproject` 的 `common` gitlink。查询网络失败不当作分支缺失。缺失引用、Makefile 校验错误或推送失败会在矩阵任务标红并记录摘要，其他目标继续。旧的有效快照可能仍在，请核对元数据。相同工作流串行，矩阵最多 8 个并行；超过 GitHub 单矩阵 256 项时显式报错，可按系列手动执行。

**环境。** `repo init` 后展开对应 manifest，用 local manifest 在 `repo sync` 前排除 `kernel/common`。用 `repo manifest -r` 锁定项目并逐个核对真实 HEAD 和干净状态。只收录经筛选的 Git 跟踪文件、manifest 声明的 `copyfile`/`linkfile` 和两份元数据，重建由 `common` 提供的相对链接。拒绝无法安全拆分的 `common` copyfile、越界链接和未锁定项目；排除 `.repo`、`.git`、`out`、缓存和凭据路径。校验 Clang、链接器、构建入口，以及适用的 Kleaf、Bazel、Rust。

环境 ID 是 `<android>-<kernel>-<依赖 SHA256 前24位>`，依赖摘要基于规范化的实际项目路径、项目名、提交 SHA、布局指令、构建系统和格式版本。`common` 提交和月份本身不参与。同 ID 会复核完整依赖摘要及远端卷摘要；环境包实际压缩流使用独立的 SHA256。重跑仍需同步并核对依赖以决定能否复用。

**索引。** 每个 ID 的分卷放在独立 `gki-env-<id>` Release，上传后逐一比对 GitHub 返回的状态、大小和 SHA256，最后写 `entry.json`。重跑只补不存在的卷，冲突或损坏时停止。环境工作流使用跨分支的同一并发组。全部所选任务成功后，单一索引任务核对本批目标、远端条目和分卷，再读取并合并旧索引，保留其他系列和历史包。失败批次的完整分卷可以重跑复用。不要把同名 `entry.json` 当成稳定索引。

GitHub 不提供同名附件的原子替换：先暂存、回读并校验新索引，再将旧文件改名备份并切换新文件。切换间可能短暂 404，客户端应重试。失败时尝试恢复旧索引，若运行中断，下次发布先恢复 `environments.previous.json`。旧索引损坏、附件摘要缺失、并发变更均会停止更新，禁止用空索引重建覆盖。不要同时手工编辑这些 Release。

## 离线验证与跨项目夹具

安装 Python 3.10+、PyYAML、Git、Bash、GNU tar、zstd。以下测试只使用临时 Git 仓库与模拟 Release，不需要令牌。

```bash
GIT_ALLOW_PROTOCOL=file GIT_CONFIG_GLOBAL=/dev/null python3 -B -m unittest discover -s tests -v
actionlint .github/workflows/{build,kernel-source-monthly,kernel-environments}.yml
```

`tests/fixtures/` 的三个 JSON 配合 `archive.b64` 可模拟客户端下载。它是**可解压但不可用于编译**的微型测试包，仅含模拟工具、真实相对链接和锁定清单。将 Base64 解码结果按 `parts[].size` 依次切分、保存为对应 `name`，即可验证下载、合并、解压和元数据匹配。`tests/test_environments.py` 中的 `test_cross_project_fixture` 演示了这一过程。夹具中的 SHA、分支和 tag 不是已发布资源。
