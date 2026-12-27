# AstrBot JM 漫画下载插件

通过 `/jm <漫画编号>` 下载指定漫画，将图片打包为带随机密码的 ZIP 文件，并发送到发起请求的当前会话。

> 仅下载、保存和分发你拥有合法访问及使用权限的内容。请遵守所在地法律、网站服务条款和版权规定。

## 功能

- 支持私聊和群聊：文件与密码均回传到发起命令的会话。
- 支持漫画编号、`JM` 前缀编号及漫画链接作为参数。
- 下载前发送与 `jmv <漫画编号>` 等价的漫画信息，包括标题、作者、日期、页数、观看、点赞及 TAG 等。
- 支持 `/jm week` 获取当前周排行榜前 20 名，以及 `/jm help` 查看帮助菜单。
- 内置全局下载队列，可配置同时下载任务数，避免并发请求集中触发访问限制。
- 支持 `/jm status` 查看自己的活动任务和排队位置，支持 `/jm cancel` 协作取消任务。
- 支持 `/jm history` 查询自己的最近 20 条持久化下载历史。
- 支持单章和多章节漫画：解压后第一层为漫画目录；多章节图片以章节序号作为文件名前缀，便于排序且不会额外增加章节目录层级。
- 生成 8 位随机小写字母和数字密码，压缩包与密码分两条消息发送。
- 默认使用 jmcomic 的移动端 API，降低网页端访问限制造成的失败概率。
- 支持代理、AVS Cookie、请求重试及下载并发配置。
- 支持可靠的漫画编号黑名单，以及基于移动端 API TAG 的辅助黑名单。
- 下载任务在日志中记录请求者和漫画编号；可选发送成功后自动清理临时文件。

## 前置条件

- 已部署并可正常运行的 [AstrBot](https://github.com/AstrBotDevs/AstrBot)。
- Python 环境必须与 AstrBot 后端实际使用的 Python 环境一致。
- 可访问 JM 服务；受网络、地区、站点策略或登录限制影响时，可能需要配置代理或 AVS Cookie。

## 安装

### 方式一：通过 AstrBot 安装

将本仓库作为 AstrBot 插件安装。安装完成后，在 AstrBot 插件管理页面重载插件或重启 AstrBot。

### 方式二：手动安装

1. 将本仓库放入 AstrBot 的插件目录：

   ```text
   <AstrBot 数据目录>/plugins/astrbot_plugin_jm
   ```

2. 安装依赖。请使用 AstrBot 后端的 Python 执行以下命令，而不是系统中另一个 `pip`：

   ```powershell
   <AstrBot 后端 Python> -m pip install -r requirements.txt
   ```

   例如：

   ```powershell
   D:\AstrBot\backend\python\python.exe -m pip install -r requirements.txt
   ```

3. 重载插件或重启 AstrBot。

插件会优先加载仓库内的 `vendor` 依赖目录。若发布仓库时未包含该目录，则必须按上述方式安装 `requirements.txt`。

## 使用

在私聊或群聊中发送：

```text
/jm 1450016
```

以下写法也会识别：

```text
/jm JM1450016
/jm https://18comic.vip/album/1450016
```

其他命令：

```text
/jm week
/jm status
/jm cancel
/jm cancel a3f91c2b
/jm history
/jm help
```

提交下载后会返回八位任务 ID。排队任务可以立即取消；已经进入 jmcomic 下载调用的任务会标记为“取消中”，当前下载调用结束后停止，不再压缩或发送文件。

处理完成后，机器人依次发送：

1. 漫画信息。
2. 加密 ZIP 压缩包。
3. 单独发送的压缩包密码。

在 QQ(aiocqhttp/OneBot) 平台中，密码发送完成后会开始 90 秒倒计时，并自动撤回压缩包消息；密码和漫画信息不会撤回。其他平台会正常发送文件，但因平台接口限制不支持定时撤回。

ZIP 使用标准 ZipCrypto 密码保护，兼容常见解压软件。密码为随机生成的 8 位小写英文字母与数字组合；请妥善保管，不要将其视为适合长期保密用途的强加密方案。

## 解压结构

```text
JM1450016/
  001-00001.jpg
  001-00002.jpg
  002-00001.jpg
  002-00002.jpg
```

## 配置

在 AstrBot 的插件配置页面配置以下项目。修改后需要重载插件或重启 AstrBot。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `client_impl` | `api` | JM 客户端类型。默认移动端 API；遇到兼容问题时可尝试 `html`。 |
| `domain_html` | `18comic.vip`, `18comic.org` | 网页端域名列表，仅 `client_impl=html` 时使用。 |
| `proxy` | 空 | 代理地址；留空时使用系统代理，例如 `http://127.0.0.1:7890`。 |
| `avs_cookie` | 空 | AVS Cookie 值，仅在需要登录访问时填写。该字段在配置页中隐藏。 |
| `retry_times` | `5` | 单个请求失败时的重试次数。 |
| `image_threads` | `8` | 图片下载并发数。数值越高越容易触发站点访问限制。 |
| `photo_threads` | `4` | 章节下载并发数。 |
| `cleanup_after_send` | `true` | 发送结束后自动删除下载目录和 ZIP 临时文件。 |
| `max_concurrent_downloads` | `1` | 全局同时下载任务数。建议保持为 `1`，提高数值会增加访问限制和资源占用风险。 |
| `album_id_blacklist` | `[]` | 漫画编号黑名单。命中后立即拒绝，不会发起 JM 请求。 |
| `tag_blacklist` | `[]` | 辅助 TAG 黑名单，仅查询移动端 API 的 TAG。TAG 数据可能不完整，应与编号黑名单配合使用。 |

### 漫画编号黑名单

`album_id_blacklist` 是确定性拦截机制。支持在配置页面逐项填写，也支持由配置读取逻辑处理逗号或换行分隔的文本。

```json
{
  "album_id_blacklist": ["350234", "1450016"]
}
```

命中编号时，机器人会提示该漫画处于黑名单中，并且不会请求 JM 服务或创建下载任务。

### 辅助 TAG 黑名单

`tag_blacklist` 使用移动端 API 返回的 TAG 进行不区分大小写的包含匹配。例如黑名单填写 `重口` 可以匹配 TAG `重口味`：

```json
{
  "tag_blacklist": ["猎奇", "重口"]
}
```

该检查不会访问网页端。移动端 API 可能未返回全部 TAG，或 TAG 查询本身失败；此时插件会记录警告并继续下载。因此，已确认需要禁止的漫画请始终加入 `album_id_blacklist`。

### 下载队列与历史

`max_concurrent_downloads` 控制整个插件同时执行的下载任务数，其余请求按提交顺序排队。该限制是插件级全局限制，不是每个用户分别计算。

活动任务只保存在内存中，插件停止接收新任务时会取消尚未开始的排队任务。运行中的 jmcomic 同步下载不会被强制终止，以避免损坏文件或影响 AstrBot 进程。

历史记录保存在插件数据目录的 `history.json` 中，每个用户最多保留最近 20 条。用户只能通过命令查看和取消自己的任务。

## 日志

插件会在 AstrBot 日志中输出关键步骤，例如：

```text
[JM] 用户 Enigfrank/3248486103 请求下载 JM350234
[JM] 任务 a3f91c2b 结束：用户=Enigfrank/3248486103，JM350234，状态=completed
[JM] JM350234 移动端 API TAG 检查：漫画 TAG=[...]，黑名单=[...]，命中=[]
[JM] JM350234 命中漫画编号黑名单，已跳过下载
```

## 常见问题

### 提示“缺少 jmcomic 依赖”或“依赖加载失败”

通常是依赖装到了系统 Python，而 AstrBot 使用另一个 Python。请用 AstrBot 后端的解释器重新安装：

```powershell
<AstrBot 后端 Python> -m pip install -r requirements.txt
```

随后重载插件或重启 AstrBot。若仓库包含 `vendor`，请确认其目录完整且当前 AstrBot 进程拥有读取权限。

### 出现 403、地区限制或爬虫识别

保持 `client_impl=api`，这是默认且优先推荐的模式。若服务仍不可用，请检查网络、代理或 AVS Cookie；站点策略变化也可能导致下载失败。

### TAG 黑名单没有拦截

查看日志中的“移动端 API TAG 检查”项。该机制仅能匹配 API 实际返回的 TAG，不能保证 TAG 完整。请将需要绝对阻止的漫画编号加入 `album_id_blacklist`。

### 压缩包发送后文件仍占用磁盘

确认 `cleanup_after_send` 已开启。关闭该选项时，任务文件会保留在 AstrBot 的插件数据目录中，便于排查但会持续占用空间。

## 依赖与致谢

- 下载能力基于 [jmcomic](https://pypi.org/project/jmcomic/)。
- 实现思路参考 [lanyeeee/jmcomic-downloader](https://github.com/lanyeeee/jmcomic-downloader)。

## 免责声明

本项目仅提供 AstrBot 插件代码，不提供内容、账号、Cookie 或访问保证。使用者应自行承担使用行为、内容合规性及因第三方站点策略变化产生的风险。

## 许可证

本项目基于 GNU Affero General Public License v3.0 发布,详情请查看 [LICENSE](./LICENSE).

`vendor/` 目录内的第三方依赖保留各自的版权与原始许可证.
