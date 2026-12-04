# 招募资源包维护

客户端固定读取仓库的 `assets/gacha_resources.json`。清单、`assets/travelers/*.png` 和 `assets/discs/*.png` 一起就是资源包，客户端只会下载缺少或哈希变化的图片。正式包也会内置同一份资源。资源包不需要建 Release、不用修改 `app_update*.json`，也不包含任何用户数据。

## 更新资源

在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe tools/refresh_gacha_resources.py
```

脚本从 StellaBase 拉取最新中文旅人、秘纹和卡池资料。国服、日服、台服当前使用相同的普通限时池 ID、时间和 UP ID；脚本核对这三份资料，若不同则停止，不用某个区服的数据覆盖另一个。旧历史不会因为上游移除而被删掉。新规则池不通过这个脚本发布，需单独适配。

已有图片默认保留。要纠正指定图片，可加 `--refresh-image 214057`；也可以直接用正确的 PNG 替换 `assets/` 下的对应文件，然后运行脚本重算哈希。旅人优先用头像，秘纹优先用未裁切的大图。只有资料或哈希变化才递增资源版本；相同版本不应换内容。

查看差异、运行 `python -m unittest discover -s tests`，然后把清单和新增或替换的图片放进**同一个提交**。推到 GitHub 的 `main`，GitHub 版就能在下次启动获取；需要同步 Gitee 版时，把同一个提交推到 Gitee 的 `master`。维护账号需要推送权限，客户端无需令牌。
