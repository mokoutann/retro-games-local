# Battle Nations 中文本地服

在自己的 Windows 电脑上玩旧版《战场争锋》。进度保存在本机，活动和奖励可以自己设置。

## 第一次安装

**1. 下载这个项目。** 点本页绿色的 **Code → Download ZIP**。把 ZIP 解压到 `D:\Games\BattleNationsLocal`。打开解压后能看到「开始游戏.cmd」的文件夹，后面提到的文件都放在这里。

**2. 用 Steam 下载旧游戏。** 保持 Steam 登录。按键盘 **Win + R**，输入 `steam://open/console`，按回车。在 Steam 新打开的 **Console** 页面粘贴下面这一行，再按回车。

```text
download_depot 251670 251671 1046992000377466188
```

等它显示 **Depot download complete**，记住后面的文件夹位置。稍后要选里面的 `depot_251671`。

**3. 装好三样东西。** 已经有的可以跳过。

- 在 Steam 库中安装**现行版 Battle Nations**。准备客户端时会从中读取后期单位的动画和开火音效。[打开 Steam 游戏页](https://store.steampowered.com/app/251670/Battle_Nations/)
- 安装 **Python 3.13 的 Windows 64 位版本**，按默认选项安装。[下载 Python](https://www.python.org/downloads/windows/)
- 在 OpenAL 下载页选 **OpenAL 1.1 Windows Installer**，解压并运行 `oalinst.exe`。[下载 OpenAL](https://www.openal.org/downloads/)

**4. 准备活动资料。** 在「开始游戏.cmd」旁边建一个文件夹，名字叫 **资源来源**。下载 **Battle Nations 4.8.0 的 XAPK**，整个放进去，无需解压。然后双击 **下载配套资料.cmd**，等窗口提示下载完成。[安卓历史版本页](https://apkfab.com/battle-nations/com.z2.battlenations.google)

**5. 开始玩。** 双击 **准备客户端.cmd**。如果弹出选择窗口，选第 2 步下载的 `depot_251671`。看到「资源、中文和本机地址已就绪」后，双击 **开始游戏.cmd**。

## 以后怎么玩

- **进游戏**　打开 Steam，双击「开始游戏.cmd」。
- **发活动、调资源**　游戏开着时，双击「本机指挥部.cmd」。
- **备份进度**　退出游戏和服务，复制整个 `local` 文件夹。换电脑时，把它放回同一位置。

遇到下载失败或准备失败，可按窗口提示的文件名查找解决办法。[安装排错](docs/安装排错.md) · [账号、联机和活动设置](docs/游玩与联机.md)

## 问题反馈

如遇到问题，请将所用版本、复现步骤及相关截图发送至 <mokou402@gmail.com>。
