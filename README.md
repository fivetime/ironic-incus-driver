# ironic-incus-driver

让 Ironic 像管理裸金属一样安装、重装和擦除 Incus 实例（主要是系统容器）。

系统容器没有固件，启动不了 Ironic 的临时系统（IPA），所以标准的装机流程对它不可用。这个驱动不用临时系统，改为让 Incus 重建实例的根盘：

```
Ironic（本仓库的 incus 硬件类型）
   │  Redfish：电源、硬件检查，以及 SushyTools.Rebuild / SushyTools.Erase
   ▼
sushy-tools（fivetime/openstack-sushy-tools，跑在 Incus 宿主机上）
   │  本机 Incus socket
   ▼
Incus：清空根盘，从镜像新建，写入 cloud-init 配置
```

Ironic 不连接 Incus，也不需要 Incus 的证书，用的仍是节点原有的 Redfish 地址和密码。

## 能做什么

| Ironic 操作 | 实际动作 |
|---|---|
| 部署、重装（rebuild） | 关机，用镜像重建根盘，写入 cloud-init 配置，开机 |
| 自动清理、手动清理 `deploy.erase_devices` | 关机，删除根盘，换成空盘 |
| 卸载（undeploy） | 关机，随后自动清理 |
| 电源、硬件检查 | 与 `redfish` 硬件类型相同 |

不支持救援、RAID、BIOS 设置、固件升级和控制台。实例本身的创建和删除不归 Ironic 管，就像物理机要先上架。

重建只换根盘，实例的名字、UUID、网卡和资源限制都保留。

## 安装

1. 每台 Incus 宿主机上的 sushy-tools 要带 `SushyTools.Rebuild` 动作，见它的文档 *Systems resource driver: Incus*。

2. 把本包装进 Ironic 的 Python 环境（API 和 conductor 用同一个镜像即可）：

   ```
   pip install --no-deps git+https://github.com/fivetime/ironic-incus-driver@<提交号>
   ```

3. 在 `ironic.conf` 里把下面的值**加到**原有的列表中：

   ```ini
   [DEFAULT]
   enabled_hardware_types = ...,incus
   enabled_boot_interfaces = ...,incus
   enabled_deploy_interfaces = ...,incus
   enabled_management_interfaces = ...,incus
   ```

   sushy-tools 用了自签证书时，可以用 `[incus] verify_ca` 指定默认的 CA。

   其余接口类型还要启用 `redfish`（电源、检查）和各自的空实现（`no-bios`、`no-console`、`no-firmware`、`no-raid`、`no-rescue`、`no-vendor`）。除 `no-firmware`、`no-inspect` 等被改写过的列表外，它们都在 Ironic 的默认值里。

## 登记节点

先在实例上打标记，允许它被重建。没有标记的实例一律拒绝，写在 profile 里不算：

```
incus config set <实例> user.sushy-tools.rebuild=true
incus config get <实例> volatile.uuid
```

```
openstack baremetal node create --driver incus --name <名字> \
  --driver-info redfish_address=http://<宿主机>:8000 \
  --driver-info redfish_system_id=/redfish/v1/Systems/<volatile.uuid> \
  --driver-info redfish_username=<用户> --driver-info redfish_password=<密码>
```

`redfish_system_id` 必须填。一个 sushy-tools 管着整台宿主机上的实例，漏填时驱动会报错，不会去猜是哪一台。

建实例时要按镜像的要求配好实例，例如我们的 k8s 节点镜像需要 `security.nesting=true`，否则重建后开不了机。网卡设备要写明 `name`（如 `eth0`），静态地址靠它对应网卡。

⚠️ 纳管（`provide`）时如果开着自动清理，根盘会被擦掉。已经在用的实例要用 `adopt` 接管，并设为 `protected`。

## 部署

镜像是普通的 Incus 镜像，放在宿主机能访问的 HTTP(S) 地址上，不支持 Glance。校验和只接受 SHA-256。

| instance_info | 说明 |
|---|---|
| `image_source` | 根文件系统的地址；镜像是单个文件时就是它的地址 |
| `image_checksum` | `image_source` 的 SHA-256；也可以用 `image_os_hash_algo=sha256` 加 `image_os_hash_value` |
| `incus_metadata_source` | 镜像分成两个文件时，元数据包（`*.incus.tar.xz`）的地址 |
| `incus_metadata_checksum` | 元数据包的 SHA-256 |

配置盘要用 JSON 形式，ISO 不支持：

- `user_data`：原样交给 cloud-init。
- `meta_data`：用到 `hostname`（或 `name`）和 `public_keys`。
- `network_data`：转换成 cloud-init 的网络配置。系统容器按 MAC 找到网卡名（如 `eth0`）再写配置，虚拟机按 MAC 匹配。支持静态地址、DHCP、SLAAC、路由和 DNS；bond 和 VLAN 应该在 Incus 的网卡设备上配置，这里会报错。
- `vendor_data`：不支持。

每次重建都会替换实例上原有的 cloud-init 配置，没给的项会被删除。

Ubuntu 云镜像默认不让 root 登录，`public_keys` 里的密钥要用 `ubuntu` 用户登录。

## 擦除的范围

擦除只针对根盘。实例如果还挂着别的存储卷，擦除会报错，因为那些卷里的数据会留下来。

根盘由 Incus 的存储池删除，**不会**逐块覆写。

## 接口

sushy-tools 只对打了标记的实例，在系统资源里列出这两个动作：

```
POST /redfish/v1/Systems/<UUID>/Actions/Oem/SushyTools.Rebuild
{
  "Image":    {"URL": "...", "SHA256": "..."},
  "Metadata": {"URL": "...", "SHA256": "..."},          可选
  "CloudInit": {"UserData": "...", "VendorData": "...", "NetworkConfig": "..."}   可选
}

POST /redfish/v1/Systems/<UUID>/Actions/Oem/SushyTools.Erase
{}
```

| 返回 | 含义 |
|---|---|
| 202 | 已开始，`Location` 是任务地址 |
| 400 | 请求有误 |
| 403 | 实例没有打标记 |
| 409 | 实例没有关机、已有任务在跑，或擦除时还挂着别的存储卷 |

任务是普通的 Redfish 任务，`TaskState` 为 `Running`、`Completed` 或 `Exception`，失败原因在 `Messages` 里。任务只记在内存中，sushy-tools 重启后查询会得到 404，驱动按失败处理。

## 测试

单元测试要在装有 Ironic（含 `ironic.tests`）的环境里跑：

```
python -m unittest ironic_incus_driver.tests.test_cloud_init ironic_incus_driver.tests.test_deploy
```
