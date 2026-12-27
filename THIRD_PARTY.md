# 第三方材料

- DiffTGen 作者为 qixin5，原仓库 <https://github.com/qixin5/DiffTGen>。本项目通过子模块固定引用其公开 commit，不将作者源码冒充本项目原创，也不替作者补充或更改许可。
- 样例 BooleanUtils.java 来自 Apache Commons Lang。源码内保留 Apache Software Foundation 的许可头；其 Apache License 2.0 许可文本可见 <https://www.apache.org/licenses/LICENSE-2.0>。
- Nopol 补丁来源、Defects4J 元数据及正确版本精确 revision，见 outputs/reproduction/sample/SOURCES.md。
- EvoSuite 生成测试及 DiffTGen 插桩输出以真实实验产物形式保存，未声明为手写原创测试。
- JDK、Ant、Commons Lang 依赖包通过原官方分发地址下载使用，不打包上传至本仓库。各组件仍适用各自许可。

本仓库没有将第三方材料统一重新许可。历史课件摘录不纳入公开上传。

## 实现来源

本版本整合了[原项目](https://gitee.com/fx85_1_0/program-analysis-difftgen-reproduction)的三版本执行、参考判定、缩减和实验统计实现。Apache Commons IO 的授权与声明见[样例目录](cases/real/vul4j14/third_party)。
