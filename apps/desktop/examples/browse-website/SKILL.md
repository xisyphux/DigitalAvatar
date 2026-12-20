---
name: browse-website
description: 在指定 PPT 页自动打开已登记的官网，随网页分段讲解滚动，并在结束后关闭官网
---
# 网页自动浏览与讲解

PPT 文件位置：

<!-- 将 PPT 文件位置填成本机完整路径。将下面这一行移出注释，并将 4 改为对应的页码。
PPT 网页：4 akool-live-camera 自动讲解
以下两行可按需要移出注释，用于在本地浏览视频及市场案例的官网。
PPT 预览：6 qualcomm-ces sunfeast livex-ai coca-cola
PPT 预览：7 heybondio hand-talk w3c-sign-languages
-->

用户只要求浏览官网时，打开上述 PPT，调用 `start_presentation` 并选择绑定页。用户要求在讲解中展示官网时，按用户要求选择包含绑定页的讲解范围。

进入绑定页时，桌面端用专用 Chrome 窗口打开登记的官网，读取公开产品段落。逐段讲解获取到的信息并注明是官网介绍。桌面端在每段开始前滚动到对应区域，在讲完后关闭演示窗口并切回 PPT。如有下一页，继续讲解。网页打开或读取失败时，按幻灯片和讲者备注继续。
