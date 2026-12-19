# Table of Contents

1. [Authentication / User Accounts / Permissions](#authentication--user-accounts--permissions)
    1. [Authentication](#authentication)
    2. [Creating a Dedicated User](#creating-a-dedicated-user)
    3. [Creating an API Token for a User](#creating-an-api-token-for-a-user)
    4. [Required Permissions for a User](#required-permissions-for-a-user)
2. [Configuration](#configuration)
    1. [Affinity & Anti-Affinity Rules](#affinity--anti-affinity-rules)
        1. [Affinity Rules](#affinity-rules)
        2. [Anti-Affinity Rules](#anti-affinity-rules)
        3. [Affinity / Anti-Affinity Enforcing](#affinity--anti-affinity-enforcing)
        4. [Ignore VMs](#ignore-vms)
        5. [Pin VMs to Hypervisor Nodes](#pin-vms-to-hypervisor-nodes)
            1. [Pin Guests by Pools (Node Pools)](#pin-guests-by-pools-node-pools)
    2. [API Loadbalancing](#api-loadbalancing)
    3. [Ignore Host-Nodes or Guests](#ignore-host-nodes-or-guests)
        1. [Ignored Guests on Nodes in Maintenance](#ignored-guests-on-nodes-in-maintenance)
    4. [IPv6 Support](#ipv6-support)
    5. [Logging / Log-Level](#logging--log-level)
    6. [Parallel Migrations](#parallel-migrations)
    7. [Run as a Systemd-Service](#run-as-a-systemd-service)
    8. [SSL Self-Signed Certificates](#ssl-self-signed-certificates)
    9. [Node Maintenances](#node-maintenances)
    10. [Balancing Methods](#balancing-methods)
        1. [Used Resources](#used-resources)
        2. [Assigned Resources](#assigned-resources)
        3. [Pressure (PSI) based Resources](#pressure-psi-based-resources)
        4. [Combined Methods (Weighted)](#combined-methods-weighted)
    11. [HA-Mode (ProxLB)](#ha-mode)
    12. [Power Management (experimental)](#power-management-experimental)
    13. [LXC Autoscale (vertical)](#lxc-autoscale-vertical)

## Authentication / User Accounts / Permissions
### Authentication
ProxLB supports the traditional username and password authentication method, which is familiar to many users. This method requires users to provide their credentials (username and password) to gain access to the Proxmox system. While this method is straightforward and easy to implement, it has several security limitations. Username and password combinations can be vulnerable to brute force attacks, where an attacker systematically attempts various combinations until the correct one is found. If a user's credentials are compromised through phishing, malware, or other means, the attacker can gain unauthorized access to the system. Additionally, traditional authentication does not provide granular control over permissions and access levels, potentially exposing sensitive operations to unauthorized users.

To enhance security, ProxLB supports API token authentication. API tokens are unique identifiers that are used to authenticate API requests. They offer several advantages over traditional username and password authentication. API tokens are more secure as they are typically long, random strings that are difficult to guess. They can be revoked and regenerated as needed, reducing the risk of unauthorized access. API tokens can be associated with specific user accounts that have only the required permissions, ensuring that users only have access to the resources and operations they need. Furthermore, API tokens can be used for automated scripts and applications, facilitating seamless integration with other systems and services.

When Multi-Factor Authentication (MFA) or Two-Factor Authentication (2FA) is enabled in the Proxmox cluster, the system enforces the use of API tokens for authentication. This is because traditional username and password authentication is not considered secure enough in conjunction with MFA/2FA. To ensure the highest level of security when using API tokens, follow these best practices: Use dedicated user accounts for API tokens, each with only the necessary permissions. This limits the potential impact of a compromised token. Ensure that API tokens are long, random, and unique. Avoid using easily guessable patterns or sequences. Periodically regenerate and replace API tokens to minimize the risk of long-term exposure. Store API tokens securely, using environment variables or secure vaults. Avoid hardcoding tokens in source code or configuration files. Regularly monitor and audit the usage of API tokens to detect any suspicious activity or unauthorized access.

### Creating a Dedicated User
It is advisable to avoid using the default root@pam user for balancing tasks in ProxLB. Instead, creating a dedicated user account is recommended and can be done easily. You can create a new user through the GUI, API, or CLI. While the detailed roles required for balancing are outlined in the next chapter, you can also use the following CLI commands to create a user with the necessary roles to manage Virtual Machines (VMs) and Containers (CTs):

```
pveum role add proxlb --privs Datastore.Audit,Sys.Audit,VM.Audit,VM.Migrate
pveum user add proxlb@pve --password <password>
pveum acl modify / --roles proxlb --users proxlb@pve
```

*Note: The user management can also be done on the WebUI without invoking the CLI.*

### Creating an API Token for a User
Create an API token for user proxlb@pve with token ID proxlb and deactivated privilege separation:
```
pveum user token add proxlb@pve proxlb --privsep 0
```

Afterwards, you get the token secret returned. You can now add those entries to your ProxLB config. Make sure, that you also keep the `user` parameter, next to the new token parameters.

> [!IMPORTANT]  
> The parameter `pass` then needs to be **absent**! You should also take care about the privilege and authentication mechanism behind Proxmox. You might want or even might not want to use privilege separation and this is up to your personal needs and use case.

| Proxmox API  | ProxLB Config  | Example  |
|---|---|---|
| User  | [user](https://github.com/gyptazy/ProxLB/blob/main/config/proxlb_example.yaml#L3) | proxlb@pve  |
| Token ID  | [token_id](https://github.com/gyptazy/ProxLB/blob/main/config/proxlb_example.yaml#L6) | proxlb  |
| Token Secret  | [token_secret](https://github.com/gyptazy/ProxLB/blob/main/config/proxlb_example.yaml#L7)  |  430e308f-1337-1337-beef-1337beefcafe |

*Note: The API token configuration can also be done on the WebUI without invoking the CLI.*

### Required Permissions for a User
To ensure that ProxLB operates effectively and securely, it is essential to assign the appropriate permissions to the user accounts responsible for managing the load balancing tasks. The following permissions are the minimum required for a user to perform essential ProxLB operations:

* `Datastore.Audit`: Grants the ability to audit and view datastore information.
* `Sys.Audit`: Allows the user to audit and view system information.
* `VM.Audit`: Enables the user to audit and view virtual machine details.
* `VM.Migrate`: Provides the permission to migrate virtual machines.

Assigning these permissions ensures that the user can access necessary information and perform critical operations related to load balancing without granting excessive privileges. This practice helps maintain a secure and efficient ProxLB environment.

## Configuration

### Affinity & Anti-Affinity Rules
ProxLB provides an advanced mechanism to define affinity and anti-affinity rules, enabling precise control over virtual machine (VM) placement. These rules help manage resource distribution, improve high availability configurations, and optimize performance within a Proxmox Virtual Environment (PVE) cluster. By leveraging Proxmox’s integrated access management, ProxLB ensures that users can only define and manage rules for guests they have permission to access.

ProxLB implements affinity and anti-affinity rules through a tag-based system within the Proxmox web interface. Each guest (virtual machine or container) can be assigned specific tags, which then dictate its placement behavior. This method maintains a streamlined and secure approach to managing VM relationships while preserving Proxmox’s inherent permission model.

#### Affinity Rules by Tags
<img align="left" src="https://cdn.gyptazy.com/img/proxlb-affinity-rules.jpg"/> Affinity rules are used to group certain VMs together, ensuring that they run on the same host whenever possible. This can be beneficial for workloads requiring low-latency communication, such as clustered databases or application servers that frequently exchange data.

To define an affinity rule which keeps all guests assigned to this tag together on a node, users assign a tag with the prefix `plb_affinity_$TAG`:

##### Example for Screenshot
```
plb_affinity_talos
```

As a result, ProxLB will attempt to place all VMs with the `plb_affinity_web` tag on the same host (see also the attached screenshot with the same node).

#### Affinity Rules by Pools
Antoher approach is by using pools in Proxmox. This way, it can easily also combined with other resources like backup jobs. However, in this approach you need to modify the ProxLB config file to your needs. Within the `balancing` section you can create a dict of pools, including the pool name and the affinity type. Please see the example for further details:

**Example Config**
```
balancing:
  [...]
  pools:                              # Optional: Define affinity/anti-affinity rules per pool
    dev:                              # Pool name: dev
      type: affinity                  # Type: affinity (keeping VMs together)
```

#### Anti-Affinity Rules by Tags
<img align="left" src="https://cdn.gyptazy.com/img/proxlb-anti-affinity-rules.jpg"/> Conversely, anti-affinity rules ensure that designated VMs do not run on the same physical host. This is particularly useful for high-availability setups, where redundancy is crucial. Ensuring that critical services are distributed across multiple hosts reduces the risk of a single point of failure.

To define an anti-affinity rule that ensures to not move systems within this group to the same node, users assign a tag with the prefix:

##### Example for Screenshot
```
plb_anti_affinity_ntp
```

As a result, ProxLB will try to place the VMs with the `plb_anti_affinity_ntp` tag on different hosts (see also the attached screenshot with the different nodes).

**Note:** While this ensures that ProxLB tries distribute these VMs across different physical hosts within the Proxmox cluster this may not always work. If you have more guests attached to the group than nodes in the cluster, we still need to run them anywhere. If this case occurs, the next one with the most free resources will be selected.

#### Anti-Affinity Rules by Pools
Antoher approach is by using pools in Proxmox. This way, it can easily also combined with other resources like backup jobs. However, in this approach you need to modify the ProxLB config file to your needs. Within the `balancing` section you can create a dict of pools, including the pool name and the affinity type. Please see the example for further details:

**Example Config**
```
balancing:
  [...]
  pools:                              # Optional: Define affinity/anti-affinity rules per pool
    de-nbg01-db:                      # Pool name: de-nbg01-db
      type: anti-affinity                  # Type: anti-affinity (spreading VMs apart)
````

### Affinity / Anti-Affinity Enforcing
When a cluster is already balanced and does not require further adjustments, enabling the enforce_affinity parameter ensures that affinity and anti-affinity rules are still respected. This parameter prioritizes the placement of guest objects according to these rules, even if it leads to slight resource imbalances or increased migration overhead. Regularly reviewing and updating these rules, along with monitoring cluster performance, helps maintain optimal performance and reliability. By carefully managing these aspects, you can create a cluster environment that meets your specific needs and maintains a good balance of resources.

```
balancing:
  enforce_affinity: True
```

*Note: This may have impacts to the cluster. Depending on the created group matrix, the result may also be an unbalanced cluster.*

### Ignore VMs / CTs
<img align="left" src="https://cdn.gyptazy.com/img/proxlb-ignore-vm-movement.jpg"/> Guests, such as VMs or CTs, can also be completely ignored. This means, they won't be affected by any migration (even when (anti-)affinity rules are enforced). To ensure a proper resource evaluation, these guests are still collected and evaluated but simply skipped for balancing actions. Another thing is the implementation. While ProxLB might have a very restricted configuration file including the file permissions, this file is only read- and writeable by the Proxmox administrators. However, we might have user and groups who want to define on their own that their systems shouldn't be moved. Therefore, these users can simpy set a specific tag to the guest object - just like the (anti)affinity rules.

To define a guest to be ignored from the balancing, users assign a tag with the prefix `plb_ignore_$TAG`:

#### Example for Screenshot
```
plb_ignore_dev
```

As a result, ProxLB will not migrate this guest with the `plb_ignore_dev` tag to any other node.

**Note:** Ignored guests are really ignored. Even by enforcing affinity rules this guest will be ignored. The only exception is a node in maintenance when `maintenance_overrides_ignore` is enabled (see [Ignored Guests on Nodes in Maintenance](#ignored-guests-on-nodes-in-maintenance)).

### Pin VMs to Specific Hypervisor Nodes
<img align="left" src="https://cdn.gyptazy.com/images/proxlb-tag-node-pinning.jpg"/> Guests, such as VMs or CTs, can also be pinned to specific nodes in the cluster. This might be usefull when running applications with some special licensing requirements that are only fulfilled on certain nodes. It might also be interesting, when some physical hardware is attached to a node, that is not available in general within the cluster.

To pin a guest to a specific cluster node, users assign a tag with the prefix `plb_pin_$nodename` to the desired guest:

#### Example for Screenshot
```
plb_pin_node03
```

As a result, ProxLB will pin the guest `dev-vm01` to the node `virt03`.

You can also repeat this step multiple times for different node names to create a potential group of allowed hosts where a the guest may be served on. In this case, ProxLB takes the node with the lowest used resources according to the defined balancing values from this group.

**Note:** The given node names from the tag are validated. This means, ProxLB validated if the given node name is really part of the cluster. In case of a wrongly defined or unavailable node name it continous to use the regular processes to make sure the guest keeps running.

#### Pin Guests by Pools (Node Pools)
Instead of tagging every guest with `plb_pin_<node>`, the allowed nodes can be defined once for all guests of a Proxmox pool. Define the pool in the `balancing` section with a `pin` list and **without** `type`. Such a pool only restricts where its guests may run: the guests are not kept together (affinity) and not spread apart (anti-affinity), but balanced independently within the allowed nodes, using the regular `method`, `mode` and `balanciness`.

```
balancing:
  [...]
  pools:
    zone_VDI:                         # Proxmox pool with unrelated guests (e.g. licensing, attached hardware)
      pin: ['proxve4', 'proxve5', 'proxve6']
      strict: True                    # Optional, default True
```

| Option | Description |
|---|---|
| `pin` | Nodes the guests of the pool may run on. Unknown node names are logged and skipped. |
| `strict` | `True` (default): only the nodes in `pin` are used. `False`: the nodes in `pin` are preferred, but the node with the most free resources in the whole cluster is also considered. |
| `type` | Omit it (or set it to `null`) for a pure node pool. With `affinity` or `anti-affinity`, the pool additionally keeps its guests together or spreads them apart. |

`pin` and `type` can be combined, e.g. `type: anti-affinity` with a `pin` list spreads the guests of the pool over the given nodes only.

### API Loadbalancing
ProxLB supports API loadbalancing, where one or more host objects can be defined as a list. This ensures, that you can even operator ProxLB without further changes when one or more nodes are offline or in a maintenance. When defining multiple hosts, the first reachable one will be picked. You can speficy custom ports in the list. There are 4 ways of defining hosts with ports:
1. Hostname of IPv4 without port (in this case the default 8006 will be used)
2. Hostname or IPv4 with port
3. IPv6 in brackets with optional port
4. IPv6 without brackets, in this case the port is assumed after last colon

```
proxmox_api:
  hosts: ['virt01.example.com', '10.10.10.10', 'fe01::bad:code::cafe', 'virt01.example.com:443', '[fc00::1]', '[fc00::1]:443', 'fc00::1:8006']
```

### Ignore Host-Nodes or Guests
In managing a Proxmox environment, it's often necessary to exclude certain host nodes and guests from various operations. For host nodes, this exclusion can be achieved by specifying them in the ignore_nodes parameter within the proxmox_api chapter, effectively preventing any automated processes from interacting with these nodes. Guests, on the other hand, can be ignored by assigning them a specific tag that starts with or is equal to plb_ignore, ensuring they are omitted from any automated tasks or monitoring. By implementing these configurations, administrators can fine-tune their Proxmox management to focus only on relevant nodes and guests, optimizing operational efficiency and resource allocation.

```
proxmox_cluster:
  ignore_nodes: ['node01', 'node02']
```

### Ignored Guests on Nodes in Maintenance
By default, an ignored guest (tag `plb_ignore*` or listed in `ignore_guests`) is never moved, not even when its node is set to maintenance via `maintenance_nodes`. The administrator has to move it by hand.

With `maintenance_overrides_ignore` enabled, maintenance wins over ignore: an ignored guest that runs on a node in maintenance is moved off that node like any other guest. Its affinity and anti-affinity rules are respected, so a guest tagged `plb_anti_affinity_<group>` is not placed next to the other members of its group. Once the guest runs on a node that is not in maintenance, it is ignored again: ProxLB never moves it for balancing.

```
balancing:
  maintenance_overrides_ignore: True
```

**Note:** Guests are often ignored because they cannot be migrated, e.g. with PCI passthrough or local devices. Only enable this option when all ignored guests can be migrated, otherwise the migration of such a guest fails when its node goes into maintenance.

### IPv6 Support
Yes, ProxLB fully supports IPv6.

### Logging / Log-Level
ProxLB supports systemd for seamless service management on Linux distributions. To enable this, create a proxLB.service file in /etc/systemd/system/ from `service/proxlb.service` within this repository.

On systems without systemd, such as FreeBSD and macOS, ProxLB runs with similar configurations but logs to stdout and stderr. The logging level and verbosity can be set in the `service` section of the configuration file:

```
service:
  log_level: DEBUG
```

ProxLB only support the following log levels:
* INFO
* WARNING
* CRITICAL
* DEBUG

### Parallel Migrations
By default, parallel migrations are deactivated. This means, that a guest object gets migrated and the migration job is being watched until the VM or CT got moved to a new node. However, this may take a lot of time and many environments are fast enough to handle the IO load for multiple guest objects. However, there are always corner cases and this depends on your setup. Parallel migrations can be enabled by setting `parallel` to `True` within the `balancing` chapter:

```
balancing:
  parallel: False
```

### Run as a Systemd-Service
The proxlb systemd unit orchestrates the ProxLB application. ProxLB can be used either as a one-shot solution or run periodically, depending on the configuration specified in the daemon chapter of its configuration file.

```
service:
  daemon: False
    schedule:
      interval: 12
      format: hours
```

In this configuration:
* `daemon`: False indicates that the ProxLB application is not running as a daemon and will execute as a one-shot solution.
* `schedule`: 12 defines the interval for the schedule, specifying how often rebalancing should be done if running as a daemon.
* `format`: Defines the given format of schedule where you can choose between `hours` or `minutes`.

### SSL Self-Signed Certificates
If you are using SSL self-signed certificates or non-valid certificated in general and do not want to deal with additional trust levels, you may also disable the SSL validation. This may mostly be helpful for dev- & test labs.

SSL certificate validation can be disabled in the `proxmox_api` section in the config file by setting:
```
proxmox_api:
    ssl_verification: False
```

*Note: Disabling SSL certificate validation is not recommended.*

### Node Maintenances
To exclude specific nodes from receiving any new workloads during the balancing process, the `maintenance_nodes` configuration option can be used. This option allows administrators to define a list of nodes that are currently undergoing maintenance or should otherwise not be used for running virtual machines or containers.

```yaml
maintenance_nodes:
  - virt66.example.com
```

which can also be written as:

```yaml
maintenance_nodes: ['virt66.example.com']
```

The maintenance_nodes key must be defined as a list, even if it only includes a single node. Each entry in the list must exactly match the node name as it is known within the Proxmox VE cluster. Do not use IP addresses, alternative DNS names, or aliases—only the actual cluster node names are valid. Once a node is marked as being in maintenance mode:

* No new workloads will be balanced or migrated onto it.
* Any existing workloads currently running on the node will be migrated away in accordance with the configured balancing strategies, assuming resources on other nodes allow. 

This feature is particularly useful during planned maintenance, upgrades, or troubleshooting, ensuring that services continue to run with minimal disruption while the specified node is being worked on.

Maintenance mode can also be scheduled with `maintenance_nodes_schedule` under `proxmox_cluster`. ProxLB evaluates the schedule during each runtime cycle, adds matching nodes to the runtime maintenance list, and removes them again once the active window is over.

```yaml
proxmox_cluster:
  maintenance_nodes_schedule:
    duration: 3       # Hours after the configured start time
    pre-migration: 10 # Minutes before the configured start time
    schedules:
      virt77.example.com:
        - 'Monday, 8:00'
```

In this example, `virt77.example.com` enters maintenance mode every Monday at 07:50 and leaves it at 11:00. Schedule entries use the format `Weekday, H:MM` or `Weekday, HH:MM`.

## 10. Balancing Methods
ProxLB provides multiple balancing modes that define *how* resources are evaluated and compared during cluster balancing.
Each mode reflects a different strategy for determining load and distributing guests (VMs or containers) between nodes.

Depending on your environment, provisioning strategy, and performance goals, you can choose between:

| Mode | Description | Typical Use Case |
|------|--------------|------------------|
| `used` | Uses the *actual runtime resource usage* (e.g. CPU, memory, disk). | Dynamic or lab environments with frequent workload changes and tolerance for overprovisioning. |
| `assigned` | Uses the *statically defined resource allocations* from guest configurations. | Production or SLA-driven clusters that require guaranteed resources and predictable performance. |
| `psi` | Uses Linux *Pressure Stall Information (PSI)* metrics to evaluate real system contention and pressure. | Advanced clusters that require pressure-aware decisions for proactive rebalancing. |

### 10.1 Used Resources
When **mode: `used`** is configured, ProxLB evaluates the *real usage metrics* of guest objects (VMs and CTs).
It collects the current CPU, memory, and disk usage directly from the Proxmox API to determine the *actual consumption* of each guest and node.

This mode is ideal for **dynamic environments** where workloads frequently change and **overprovisioning is acceptable**. It provides the most reactive balancing behavior, since decisions are based on live usage instead of static assignment.

Typical scenarios include:
- Production environments to distribute workloads across the nodes.
- Test or development clusters with frequent VM changes.
- Clusters where resource spikes are short-lived.
- Environments where slight resource contention is tolerable.

#### Example Configuration
```yaml
balancing:
  mode: used
```

#### Ignore ZFS ARC Memory
On nodes with ZFS, Proxmox VE reports the ZFS ARC as used memory, although ZFS shrinks the ARC again as soon as the memory is needed. A growing or shrinking ARC on a single node can therefore trigger migrations while the guests did not change at all. When `ignore_zfs_arc` is enabled, ProxLB subtracts the ARC size from the used memory of each node before balancing.

```yaml
balancing:
  mode: used
  ignore_zfs_arc: True
```

The ARC size is read from the rrd data of the node, which only contains it on PVE 9 and newer. On older nodes the option has no effect, so in mixed clusters these nodes still count their ARC as used memory. ProxLB uses the latest rrd entry holding a value, so the value can be about a minute old. Keep in mind that ZFS does not shrink the ARC below `zfs_arc_min`. The option is disabled by default.

### 10.2 Assigned Resources
When **mode: `assigned`** is configured, ProxLB evaluates the *provisioned or allocated resources* of each guest (VM or CT) instead of their runtime usage.
It uses data such as **CPU cores**, **memory limits**, and **disk allocations** defined in Proxmox to calculate how much of each node’s capacity is reserved.

This mode is ideal for **production clusters** where:
- Overcommitment is *not allowed or only minimally tolerated*.
- Each node’s workload is planned based on the assigned capacities.
- Administrators want predictable resource distribution aligned with provisioning policies.

Unlike the `used` mode, `assigned` focuses purely on the *declared configuration* of guests and remains stable even if actual usage varies temporarily.

Typical scenarios include:
- Enterprise environments with SLA or QoS requirements.
- Clusters where workloads are sized deterministically.
- Situations where consistent node utilization and capacity awareness are crucial.

#### Example Configuration
```yaml
balancing:
  mode: assigned
```

### 10.3 Pressure (PSI) based Resources
> [!IMPORTANT]
> PSI based balancing is still in beta! If you find any bugs, please raise an issue including metrics of all nodes and affected guests. You can provide metrics directly from PVE or Grafana (via node_exporter or pve_exporter).

When **mode: `psi`** is configured, ProxLB uses the **Linux Pressure Stall Information (PSI)** interface to measure the *real-time pressure* on system resources such as **CPU**, **memory**, and **disk I/O**.
Unlike the `used` or `assigned` modes, which rely on static or average metrics, PSI provides *direct insight into how often and how long tasks are stalled* because of insufficient resources.

This enables ProxLB to make **proactive balancing decisions** — moving workloads *before* performance degradation becomes visible to the user.

**IMPORTANT**: Predicting distributing workloads is dangerous and might not result into the expected state. Therefore, ProxLB migrates only a single instance each 60 minutes to obtain new real-metrics and to validate if further changes are required. Keep in mind, that migrations are also costly and should be avoided as much as possible.

PSI metrics are available for both **nodes** and **guest objects**, allowing fine-grained balancing decisions:
- **Node-level PSI:** Detects cluster nodes under systemic load or contention.
- **Guest-level PSI:** Identifies individual guests suffering from memory, CPU, or I/O stalls.

### PSI Metrics Explained
Each monitored resource defines three pressure thresholds:
| Key | Description |
|-----|--------------|
| `pressure_some` | Indicates partial stall conditions where some tasks are waiting for a resource. |
| `pressure_full` | Represents complete stall conditions where *all* tasks are blocked waiting for a resource. |
| `pressure_spikes` | Defines short-term burst conditions that may signal saturation spikes. |

These thresholds are expressed in **percentages** and represent how much time the kernel reports stalls over specific averaging windows (e.g. 5s, 10s, 60s).

### Example Configuration

```yaml
balancing:
  mode: psi
  psi:
    nodes:
      memory:
        pressure_full: 0.20
        pressure_some: 0.20
        pressure_spikes: 1.00
      cpu:
        pressure_full: 0.20
        pressure_some: 0.20
        pressure_spikes: 1.00
      disk:
        pressure_full: 0.20
        pressure_some: 0.20
        pressure_spikes: 1.00
    guests:
      memory:
        pressure_full: 0.20
        pressure_some: 0.20
        pressure_spikes: 1.00
      cpu:
        pressure_full: 0.20
        pressure_some: 0.20
        pressure_spikes: 1.00
      disk:
        pressure_full: 0.20
        pressure_some: 0.20
        pressure_spikes: 1.00
```

### 10.4 Combined Methods (Weighted)
By default ProxLB compares nodes by a single resource (`balancing.method`). With the optional `balancing.method_weights` several resources can be combined, so that e.g. a node with free memory but a saturated CPU is no longer picked as the best target.

The load of a node is the weighted average of the percentages of the weighted resources in the configured `mode` (`used` or `assigned`):

```
load = (w_memory * memory% + w_cpu * cpu% + w_disk * disk%) / (w_memory + w_cpu + w_disk)
```

This value is used for the `balanciness` spread, for choosing the target node and for deciding which node is the most loaded one. Resources with a weight of `0` (or not listed) are ignored. If a threshold (`memory_threshold`, `cpu_threshold`, `disk_threshold`) is defined for a weighted resource, it is checked for that resource on its own: exceeding any of them triggers balancing.

Notes:
* Without `method_weights` the behaviour is exactly the same as before; only `balancing.method` is used.
* `method_weights` is not used in the `psi` mode; the PSI mode keeps using `balancing.method`.
* Resource checks of a target node (does the guest fit?) are not changed by this option.
* Users of the external solver can use the solver methods (e.g. `global_smart`) instead.

#### Example Configuration
```yaml
balancing:
  method: memory          # used when method_weights is not set
  mode: used
  method_weights:
    memory: 2
    cpu: 1
```

### 11. HA-Mode
ProxLB can operate in High Availability mode on Proxmox VE clusters. When enabled, ProxLB only runs on the node currently elected as the Proxmox VE HA Manager. All other nodes remain passive. Currently, this feature is limited to setups where ProxLB is directly installed on Proxmox VE nodes and does not support Docker or installations where ProxLB is not running on PVE nodes.

Before each execution, ProxLB verifies whether the local node is the active HA Manager. If not, the run is skipped automatically. This ensures:

- A single active ProxLB instance per cluster
- Automatic failover during HA Manager elections
- No duplicate or conflicting load balancer updates

#### Requirements

- Proxmox VE **8.4 or newer**
- HA services enabled and configured within the cluster
- ProxLB installed on all nodes that may become HA Manager
    - HA is **only** supported when running on Proxmox VE nodes!

#### Configuration
Make sure to enable the HA mode on all instances to avoid parallel evaluations on different nodes!

```yaml
service:
  enable_ha: true
```

### 12. Power Management (experimental)
ProxLB can put nodes into standby when the cluster load is low and wake them up again when the load rises (similar to VMware DRS DPM). This feature is **experimental**, disabled by default and runs in **dry-run** mode by default: it only logs what it would do until `dry_run: False` is set.

How it works (one step per ProxLB run):
1. **Drain:** When the projected load of the cluster *without* a node is below `low_threshold` for all configured `resources`, the least used eligible node is drained. It is set to maintenance for ProxLB, so the regular maintenance logic migrates its guests away.
2. **Shutdown:** When a draining node has no running guests left, it is shut down via the Proxmox API (`POST /nodes/{node}/status command=shutdown`).
3. **Wake:** When the cluster load reaches `high_threshold` for any configured resource, draining is cancelled and one node that ProxLB has shut down is woken up via the Proxmox API (`POST /nodes/{node}/wakeonlan`).

Safety rules:
* Only nodes listed in `nodes` are ever drained, shut down or woken up.
* At least `min_online_nodes` **and** a quorum majority of all cluster nodes stay online.
* Only one node is drained at a time, and `cooldown` seconds must pass between drains.
* A drain is cancelled when guests are still running on the node after `drain_timeout` seconds (e.g. guests with local disks that cannot be migrated). Ignored guests are never moved, so a node with ignored guests is never shut down.
* The node ProxLB itself runs on is never shut down.
* Only nodes that ProxLB has shut down are woken up. After a wake, ProxLB waits `wake_wait` seconds before waking another node.
* Offline nodes are not used for balancing; a run does not abort because of them.

#### Requirements
* Wake-on-LAN must be enabled in the BIOS/NIC of the eligible nodes and the MAC address must be set on each node: `pvenode config set --wakeonlan <MAC>` (run on that node).
* The API user needs `Sys.PowerMgmt` on `/nodes/{node}`.
* The state (which nodes are drained or shut down by ProxLB) is kept in `state_file`. When ProxLB runs in HA mode, place it on storage that all ProxLB instances share.
* Check the HA settings of your guests: HA-managed guests are migrated by the maintenance logic like other guests.

#### Configuration
```yaml
power_management:
  enable: True
  dry_run: True               # Only log decisions; set to False to really drain, shut down and wake nodes
  nodes: ['virt04', 'virt05'] # Nodes that may be put into standby
  min_online_nodes: 2         # Never fewer online nodes (the quorum majority is always kept as well)
  resources: ['memory', 'cpu']
  low_threshold: 40           # Drain a node when the cluster load without it stays below this value (%)
  high_threshold: 75          # Wake a node when the cluster load reaches this value (%)
  cooldown: 3600              # Seconds between drains
  drain_timeout: 3600         # Cancel a drain when guests remain after this time (s)
  wake_wait: 600              # Seconds to wait after a wake before waking another node
  state_file: /var/lib/proxlb/power_management.json
```

### 13. LXC Autoscale (vertical)
ProxLB can adjust the CPU cores and memory of LXC containers to their usage, similar to [proxmox-lxc-autoscale](https://github.com/fabriziosalmi/proxmox-lxc-autoscale). It runs once per ProxLB run, before balancing, so the balancing already uses the new sizes. It is disabled by default and runs in dry-run mode (log only) until `dry_run: False` is set.

Differences to proxmox-lxc-autoscale: ProxLB only uses the Proxmox API (no SSH, no cgroup files, works from the ProxLB container or an external machine), takes the CPU usage as the average of the last hour (RRD) instead of a single sample, and only scales vertically (no cloning, CPU pinning or off-peak mode).

**Which containers?** Only containers you opt in (VMs are never touched):
* the ID or name is listed in `lxc_containers`, or in the `lxc_containers` of a tier,
* or the container has the tag `plb_autoscale` (defaults) or `plb_autoscale_<tier>` (that tier).
`ignore_lxc` always wins. ProxLB's own `plb_ignore` tag does not stop autoscaling (only migrations).

**Safe scale-down (defaults):** growing is fast, shrinking is slow and never below what a container really needed:
* **never below the peak:** memory not below `memory_peak_headroom` (1.3) x the highest use of the last `memory_peak_window` (7 days), cores not below `cpu_peak_headroom` (1.25) x the busiest minute of the last `cpu_peak_window` (24 h), both from the container's RRD history (`cf=MAX`, cached 10 minutes). Without history nothing is scaled down.
* **wait:** only `cooldown_down` seconds (24 h) after the last change of the container and `min_uptime_down` seconds (24 h) after it (re)started; growing still only waits `cooldown`.
* **in steps:** at most `down_step_percent` (50%) per scale-down, so 8 GB goes 4 GB, then (a day later) 2 GB, ...
* **flap guard:** a container that has to grow again within `flap_window` (7 days) after a scale-down keeps that size as its minimum for `flap_floor_duration` (30 days); the report lists it under `floors`.
* explicit limits (`max_cores`, `max_memory`) are still enforced right away.

Set `cooldown_down: 0`, `min_uptime_down: 0` and `down_step_percent: 100` for the old one-step behaviour.

**OOM guard (on by default):** every `oom_check_interval` seconds (default 30) ProxLB reads the new lines of each node's journal (`GET /nodes/{node}/journal`) and looks for kernel OOM kills in containers (`oom-kill: ... oom_memcg=/lxc/<id>`). For every autoscaled container with OOM kills it:
* adds the tag `plb_autoscale_no_ram_down`, so its memory is **never scaled down again** (remove the tag yourself once the app is fixed),
* grows its memory by `oom_grow_percent` (default `50`) right away, ignoring the cooldown, up to `max_memory` and the free host memory (`0` = only add the tag; a `..._no_ram_up` hold blocks the growth),
* remembers the kills; the GUI shows a red **OOM** badge next to the container.

The first scan looks back `oom_lookback` seconds (default 86400 = one day). Reading the journal needs **`Sys.Syslog`** for the ProxLB API user (`proxlb-lxc.sh --autoscale` and `--upgrade` add it to the `ProxLB` role); without it ProxLB logs a warning and the guard does nothing. Turn it off with `oom_guard: False`.

**Hold tags (block one direction or one resource):** tag a container to keep autoscale from making certain changes. These tags only limit an autoscaled container; they never put one in scope.

| Tag | Blocks |
|---|---|
| `plb_autoscale_no_down` | every scale-down: cores, memory (also bringing it down to `max_cores` / `max_memory`) |
| `plb_autoscale_no_up` | every scale-up: cores, memory, disk (also raising it to `min_cores`) |
| `plb_autoscale_no_cpu` / `plb_autoscale_no_ram` | any change of the cores / the memory |
| `plb_autoscale_no_cpu_down`, `plb_autoscale_no_cpu_up` | the cores in one direction |
| `plb_autoscale_no_ram_down`, `plb_autoscale_no_ram_up` | the memory in one direction (`memory` and `mem` work for `ram` too) |
| `plb_autoscale_no_disk` | growing the root disk |

Tags combine, e.g. `plb_autoscale;plb_autoscale_no_cpu_down;plb_autoscale_no_ram_down` keeps a container from ever shrinking but lets it grow. With another `tag` setting the prefix changes accordingly (`<tag>_no_down`, ...). The GUI shows them next to the container name, e.g. *hold CPU ↓ RAM ↓*.

**Rules per container and run:**
| Situation | Action |
|---|---|
| CPU (1h average) > `cpu_upper_threshold` | add `core_min_increment`..`core_max_increment` cores (enough to reach the middle of both thresholds), up to `max_cores` and the host's cores minus `reserve_cpu_percent` |
| CPU < `cpu_lower_threshold` | right-size in one step to the fewest cores that bring the usage to the middle of both thresholds, down to `min_cores` |
| cores > `max_cores`, cores < `min_cores` or memory > `max_memory` | bring the container back within its limits in one step (`max_*` is enforced even with `scale_down: False`) |
| Memory > `memory_upper_threshold` | add at least `memory_min_increment` MB (enough to reach the middle of both thresholds), up to `max_memory` and the free host memory minus `reserve_memory_percent` |
| Memory < `memory_lower_threshold` | shrink to the size that keeps the usage in the middle of both thresholds, never below `min_memory`, and only when at least `min_decrease_chunk` MB is freed |
| Root disk > `disk_upper_threshold` (with `scale_disk: True`) | grow the rootfs live to the size that brings the usage to `disk_target_threshold`, at least `disk_min_increment` GB, never above `max_disk` GB. Skipped when the rootfs storage would keep less than `reserve_disk_percent` free. Disks are **never shrunk** (also not when they are larger than `max_disk`) |

After a change, the container is left alone for `cooldown` seconds. `scale_down: False` only allows growing. `scale_down_cpu: False` only stops lowering the cores (the tag `plb_autoscale_no_cpu_down` does the same per container). `max_cores: 0` removes the own core limit: a container may then grow up to the cores of its node minus `reserve_cpu_percent`. Changes are applied live (`PUT /nodes/{node}/lxc/{vmid}/config`, for disks `PUT /nodes/{node}/lxc/{vmid}/resize`, no restart). Disk scaling is off by default (`scale_disk: False`); only the rootfs is grown, mount points are left alone.

**Live autoscale (every few seconds):** with `interval` (seconds, down to `1`) the ProxLB container's `proxlb-agent` keeps a live autoscale loop running (`proxlb -a --live -j`) next to the normal runs, which then skip autoscaling:
* every check is **one** `GET /cluster/resources` call (not the full guest scan of a run), so even `interval: 1` is light on the API,
* CPU: it keeps the CPU history of every container in memory; it **scales up** on the average of the last `cpu_window` seconds (default `60`) and **scales down** only on the average of the last `cpu_window_down` seconds (default `3600`), so a short pause never shrinks a busy container. Right after a (re)start both fall back to the container's RRD average of the last hour,
* memory and disk use the current values; limits, tiers, `cooldown` and `dry_run` work as in the normal runs,
* it follows `lxc_autoscale.dry_run` only, not the balancing dry-run of scheduled runs (the `proxlb-active` tag), and only previews while the cluster is degraded,
* the agent restarts the loop when it stops or `proxlb.yaml` changes, and rewrites the container notes (the GUI status) only when something changes, not on every check.

Proxmox refreshes guest usage about every 10 seconds (`pvestatd`), so checks faster than that mostly see the same numbers; `interval: 1` still reacts within one refresh. After a change a container waits `cooldown` seconds (default 600) before the next change; lower it for faster follow-up steps.

**Permissions:** the ProxLB API user needs `VM.Config.CPU` and `VM.Config.Memory`, and for disk scaling `VM.Config.Disk`, `VM.Config.Options` (Proxmox checks it on LXC resize) and `Datastore.AllocateSpace` (on `/`, or `/vms/<id>` plus `/storage/<id>`):
`pveum role modify ProxLB --privs Datastore.Audit,Sys.Audit,VM.Audit,VM.Migrate,VM.Config.CPU,VM.Config.Memory,VM.Config.Disk,VM.Config.Options,Datastore.AllocateSpace,Sys.Syslog` (`Sys.Syslog` for the OOM guard)
(`proxlb-lxc.sh` / `proxlb-external` do this with `--autoscale` and keep these rights on later runs).

#### Example Configuration
```yaml
lxc_autoscale:
  enable: True
  dry_run: True                 # log only; set to False to apply
  lxc_containers: [101, 'web1'] # IDs or names (or use the tag plb_autoscale)
  ignore_lxc: [104]
  defaults:                     # these are the built-in defaults
    cpu_upper_threshold: 80
    cpu_lower_threshold: 20
    memory_upper_threshold: 80
    memory_lower_threshold: 20
    min_cores: 1
    max_cores: 4                # 0 = the cores of the node the container runs on
    min_memory: 512             # MB
    max_memory:                 # MB, empty = only limited by the host
    core_min_increment: 1
    core_max_increment: 2
    memory_min_increment: 256   # MB
    min_decrease_chunk: 128     # MB
    scale_down: True
    scale_down_cpu: True        # False: never lower the cores (memory can still shrink)
    scale_disk: False           # grow the rootfs when it fills up (never shrinks)
    disk_upper_threshold: 85    # % used that triggers growing
    disk_target_threshold: 70   # % used after growing
    disk_min_increment: 2       # GB
    max_disk: 32                # GB, never grown beyond this
  tiers:                        # override any default per group of containers
    databases:
      lxc_containers: [110, 111]   # or tag the containers with plb_autoscale_databases
      min_cores: 2
      max_cores: 8
      min_memory: 4096
      scale_down: False
  reserve_cpu_percent: 10       # host cores never handed out to a single container
  reserve_memory_percent: 10    # host memory kept free
  reserve_disk_percent: 10      # free space kept on the rootfs storage when growing a disk
  cooldown: 600                 # seconds between changes of one container
  interval: 1                   # proxlb-agent: live check every second (0 = only with the runs)
  cpu_window: 60                # live: scale up on the CPU average of the last 60 s
  cpu_window_down: 3600         # live: scale down only on the CPU average of the last hour
  oom_guard: True               # OOM kill seen -> tag <tag>_no_ram_down + grow memory (needs Sys.Syslog)
  oom_grow_percent: 50          # memory growth after an OOM kill (0 = only the tag)
  oom_check_interval: 30        # seconds between journal scans
  cooldown_down: 86400          # scale down only 24 h after the last change ...
  min_uptime_down: 86400        # ... and 24 h after a (re)start
  down_step_percent: 50         # at most -50% per scale-down
  memory_peak_window: 604800    # never below 1.3x the memory peak of 7 days
  cpu_peak_window: 86400        # never below 1.25x the busiest minute of 24 h
  state_file: /var/lib/proxlb/lxc_autoscale.json
```
