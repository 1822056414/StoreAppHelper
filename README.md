# StoreAppHelper · 应用安装与更新助手

简体中文 · [English](docs/README.en.md) · [日本語](docs/README.ja.md) · [Français](docs/README.fr.md) · [Deutsch](docs/README.de.md) · [Русский](docs/README.ru.md)

StoreAppHelper 是适用于 Windows 10 / 11 x64 的便携工具，可搜索 Microsoft Store 中的应用，下载受支持的安装包，并通过 Windows 安装或更新 `.appx`、`.msix`、`.appxbundle` 和 `.msixbundle`。

## 使用

下载 Windows x64 压缩包，解压后运行 `StoreAppHelper.exe`。便携版已包含 Python 运行环境。可在窗口顶部的「语言」菜单切换简体中文、英语、日语、法语、德语或俄语。切换立即生效，程序会记住选择。[最新发布版](https://github.com/1822056414/StoreAppHelper/releases/latest)

1. **在线下载。** 在在线页面输入应用名称、Microsoft Store 详情页链接或 12 位 Product ID，开始搜索或解析。按名称搜索时，先核对结果中的发布者，再选择应用并解析安装包。
2. **选择安装包。** 核对版本及架构，选中主包，选择仅下载或下载安装。Retail 通道对应正式版本。跨架构的安装包可仅下载。
3. **安装本地包。** 打开已有的主包。程序会检查同一目录下可用的依赖，也可手动补充依赖文件或目录。确认版本与依赖后安装或更新。

安装通过 Windows PowerShell 的 `Add-AppxPackage` 为当前用户部署，Windows 会验证包签名。遇到 `0x80073D02` 时，可关闭相关应用后重试，或先保存工作，再启用并确认强制关闭选项。共享依赖被占用时，使用该依赖的应用也可能关闭。

## 分段下载与断点续传

微软服务器支持分段请求时，助手会自动使用最多四个连接并行下载大型安装包。服务器不支持分段时，助手会使用普通下载。

下载失败或取消后，请在原来的保存目录重新下载同一安装包。商店链接过期时，助手会尝试刷新一次。若仍无法获取链接，可重新解析，然后选择相同版本和架构。只有能确认文件与已有分段一致时，助手才会继续下载。下载完成后会核对文件长度和可用的校验值。

未完成的分段缓存在保存目录下的 `.storeapphelper-resume` 文件夹。若要放弃续传，可以关闭助手后删除该文件夹。

## 下载路线

解析商店链接或导入 HTML 结果后，选中主安装包，再点击「下载路线…」。保留默认的「自动选择（推荐）」，或从列表中选择一条微软路线，然后点击「使用此路线」。列表显示协议、主机和连接地址。

手动选择适用于当前会话中的这个主安装包，依赖包仍自动选路。手动路线不可用时，可以点击「刷新路线」后改选另一条路线，或切回自动。

### 自动模式

助手会用少量分段数据测试微软下载路线，并优先使用当前网络测试中表现较好的路线。候选路线包括同一安装包、同一校验值的微软下载链接。HTTPS 下载的候选路线也使用 HTTPS。直连时也可以测试系统 DNS 为同一微软主机名返回的最多两个公网 IP 地址。使用系统代理时，助手会继续通过代理访问。

遇到暂时故障时，助手会尝试可用的备用路线。能验证已保存的分段时，将从现有进度续传。若只有一条可用路线，则按常规流程下载。选路依据是本机当前网络的实测结果，测速请求只发往微软下载地址。商店搜索仍使用中国区目录。

## 在线服务与兼容性

- 按名称搜索会把搜索词发给 Microsoft Store 中国区简体中文目录。应用名称与描述由商店提供。部分 EXE/MSI 条目只能通过官方商店详情页继续。付费、地区受限和组织管理的应用可能需要相应的授权或其他安装方式。
- 在线解析会把所选 Product ID 和通道发给第三方服务 [store.rg-adguard.net](https://store.rg-adguard.net/)。安装包来自微软下载域名。若解析站要求在浏览器中验证，可完成验证后将结果页另存为 HTML 并导入，或粘贴微软 HTTPS 下载直链。
- 运行日志保存在 `%LOCALAPPDATA%\StoreAppHelper\Logs`。Windows 的原始诊断会保留在日志中，以便定位安装错误。

## 从源码运行

在 Windows 上安装含 Tkinter 的 Python 3.10 或更新版本，在仓库根目录运行：

```powershell
python source\app.py
python -m unittest discover -s source -v
```

构建 Windows x64 便携版时，使用 64 位 Python 3.12。

```powershell
py -3.12 -m pip install PyInstaller==6.22.3
py -3.12 build.py
```

构建结果位于 `dist/StoreAppHelper.exe`。

Copyright © 2026 1822056414。保留所有权利。[版权信息](COPYRIGHT.md)
