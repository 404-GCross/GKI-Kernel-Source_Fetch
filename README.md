# GKI-Kernel-Source_Fetch

**自动化拉取 GKI 内核源码 | 基于 GKI_KernelSU_SUSFS 项目修改**

[![GitHub Release](https://img.shields.io/github/v/release/404-GCross/GKI-Kernel-Source_Fetch?style=flat-square)](https://github.com/404-GCross/GKI-Kernel-Source_Fetch/releases)
[![License: GPL v2](https://img.shields.io/badge/License-GPL%20v2-blue.svg?style=flat-square)](LICENSE)

---

## 📖 项目简介

本项目基于 [GKI_KernelSU_SUSFS](https://github.com/zzh20188/GKI_KernelSU_SUSFS) 项目修改而来，将其内核构建流程简化为 **GKI源码拉取与发布** 工具。

原项目是一个自动化构建 GKI 内核的项目，集成了 KernelSU / MKSU / SukiSU / ReSukiSU / KernelSU-Next + SUSFS 等特性，并支持 Droidspaces 容器、ZRAM 增强、BBG 防格机等功能。本 Fork 项目专注于 **将官方 GKI 内核源码同步、打包并发布至 GitHub Release**，方便开发者直接下载使用，避免本地重复从 Google 源拉取。

一键拉取全部完整源码：手动触发后会按 `data/` 中记录的全部版本拉取完整 AOSP kernel manifest 工作树，并分包推送到 Release。

**只需要可复用的工具链和构建脚本？** 参见 [GKI 构建环境包与独立源码](docs/build-environments.md)。环境包和 `common/` 可分别下载。`data/` 是待同步目标，实际可用的环境以 [environments.json](https://github.com/404-GCross/GKI-Kernel-Source_Fetch/releases/download/gki-build-environments/environments.json) 为准，源码以实际存在的 Git 分支为准。首次发布前索引地址可能返回 404。

---

## 🚀 快速开始

在 Linux 机器上运行以下命令即可从 Release 中拉取完整 GKI 内核源码环境到本地：

脚本启动后的第一步会选择语言（中文 / English）。如需在自动化环境中跳过语言选择，可设置 `SCRIPT_LANG=zh` 或 `SCRIPT_LANG=en`。

方式一：直连 GitHub
```bash
bash <(curl -sSL https://raw.githubusercontent.com/404-GCross/GKI-Kernel-Source_Fetch/refs/heads/main/fetch_kernel_source.sh)
```
如果不想要解压
```bash
bash <(curl -sSL https://raw.githubusercontent.com/404-GCross/GKI-Kernel-Source_Fetch/refs/heads/main/fetch_kernel_source_no-extract.sh)
```
方式二：镜像加速（国内推荐，直连失败时使用）
```bash
bash <(curl -sSL https://gh-proxy.com/https://raw.githubusercontent.com/404-GCross/GKI-Kernel-Source_Fetch/refs/heads/main/fetch_kernel_source.sh)
```
如果不想要解压
```bash
bash <(curl -sSL https://gh-proxy.com/https://raw.githubusercontent.com/404-GCross/GKI-Kernel-Source_Fetch/refs/heads/main/fetch_kernel_source_no-extract.sh)
```

脚本使用deepseek生成，测试暂无问题，有问题欢迎反馈

## 📥 下载源码包

所有完整 GKI 内核源码环境分卷均可在 Releases 页面直接下载。

## ⚙️ Actions 分工

- `一键拉取全部完整源码并推送 Release`：手动触发，按 `data/` 中记录的全部版本拉取完整 AOSP kernel manifest 工作树（源码、构建脚本、prebuilts/toolchain 等），按自动分卷大小压缩后上传到自动生成的 GitHub Release（tag 格式为 all-full-kernel-sources-YYYYMMDD-RUN_ID）。
- 一键全量 Release 上传完成后，会自动更新 `fetch_kernel_source.sh` 与 `fetch_kernel_source_no-extract.sh` 中的 `REPO` / `TAG`，让下载脚本指向最新 Release。
- `完整源码环境分包发布` / `完整源码环境发布-*` / `完整源码环境发布-自定义`：手动触发单个版本或单个 Android/kernel 系列，拉取完整源码环境并上传到自动生成的 Release，方便补包或重跑失败版本。
- `GKI 构建环境包（不含 common）`：仅手动触发，选择单系列或 `all`，输入月份或 `lts`。按实际依赖复用分卷，批次全部成功才合并独立索引。
- `每月同步内核源码目录 (common/)`：每月 1 日或手动按 `data/` 同步源码。按月份和 `lts` 区分分支，兼容原有短分支，根目录提供 `source-metadata.json`。不会下载构建环境分卷。

## 🛠 脚本功能

交互式脚本提供以下功能：

版本选择：支持 Android 12 ~ 17，内核版本 5.10 / 5.15 / 6.1 / 6.6 / 6.12 / 6.18

镜像加速：内置多个国内可用的 GitHub 镜像源

测速择优：自动测试各镜像下载速度，按速度排序供选择

自定义镜像：支持手动输入任意镜像 URL

自动校验：下载后自动 SHA256 校验，确保文件完整性

合并解压：将分卷文件合并为一个完整的 `tar.zst` 包并解压

## 📊 支持的内核版本
Android 12	5.10	43 / 66 / 81 / 101 / 198 / 246 / 256 等版本

Android 13	5.15	41 / 74 / 78 / 94 / 170 / 194 / 207 等版本

Android 14	6.1	25 / 43 / 57 / 68 / 129 / 162 / 172 / 173 等版本

Android 15	6.6	50 / 56 / 57 / 58 / 77 / 127 / 139 等版本

Android 16	6.12	23 / 30 / 38 / 58 / 69 / 81 等版本

Android 17	6.18	21 等版本

包含 LTS 长期支持版本（矩阵中的子版本号标记为 `X`）。实际子版本以同步时读取的 `common/Makefile` 为准。

## 🔗 相关链接
原项目：[GKI_KernelSU_SUSFS - 自动化构建 GKI 内核 | 集成 KernelSU + SUSFS](https://github.com/zzh20188/GKI_KernelSU_SUSFS)



## 📄 License
本项目基于 GNU General Public License v2.0 开源。详见 LICENSE 文件。
