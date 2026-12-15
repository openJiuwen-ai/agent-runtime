# Resource Elasticity

## Overview

AgentServer runs as a **dynamic instance pool**: Pods are started on demand when sessions arrive, reclaimed when idle, and standby Pods are supported. The runtime plane completes the whole process automatically. Administrators only need to set the instance pool parameters in the [Runtime Template](./Unified%20Management%20Platform/Runtime%20Resources/Runtime%20Templates.md). No manual scaling is needed.

In a cluster, each [runtime resource](./Unified%20Management%20Platform/Cluster%20Management/Runtime%20Resources.md) corresponds to an independent instance pool, and the pools do not share resources. When a user starts a session, the system matches one runtime by priority and assigns a Pod from its instance pool: it first reuses an in-use Pod with a free slot, creates a new Pod if there is none, and stops creating when the ceiling is reached. After the session ends, the slot is released, and the Pod is deleted once it has been idle longer than the reclaim time.

## Elasticity Mechanisms

| Mechanism | Behavior |
| ---- | ---- |
| **On-demand scaling** | When all existing Pods are full, a new session automatically triggers a new Pod, up to the capacity ceiling |
| **Capacity ceiling** | Max pods = ⌈Scope Concurrency ÷ Per-Pod Concurrency Limit⌉. No more Pods are created beyond it. Increase the concurrency parameters to expand |
| **Standby** | Idle pods within **Min Idle Pods** stay and are not reclaimed. They are warmed up as soon as the configuration is delivered, so new sessions need not wait for the first request |
| **Idle reclaim** | Idle pods beyond the standby count are deleted automatically after **Idle Pod TTL (s)**, so nothing idles in off-peak hours |
| **Session affinity** | A session always stays on the same Pod, and messages never move across Pods. Its slot is released only after the session is idle for longer than **Session TTL (s)** |
| **Hot configuration update** | After the pool parameters change, the pool is managed with the new parameters right away. The standby count and reclaim threshold take effect immediately, and existing sessions are not interrupted |

## Parameter Reference

The parameters are set in the **Capacity and timeouts** section of the New Runtime Template or Edit Runtime Template dialog under **Runtime Resources → Runtime Templates**. They are all required and prefilled with defaults:

![Capacity and timeouts parameters](../assets/Core%20Features/Resource%20Elasticity/elasticity-01-capacity.png)

| Parameter | Range | Default | Description |
| ---- | ---- | ---- | ---- |
| **Min Idle Pods** | Integer from 0 to 2147483647 | 0 | Standby pods kept warm. 0 means fully on demand, and no resource is used when there is no request. Capped by the maximum pod count |
| **Per-Pod Concurrency Limit** | Integer from 1 to 2147483647 | 2 | Sessions handled at the same time by one Pod. A large value makes sessions compete for resources. A small value leads to more Pods |
| **Scope Concurrency** | Integer from 1 to 2147483647 | 3 | Upper limit of sessions served at the same time by the pool. It determines the capacity ceiling |
| **Idle Pod TTL (s)** | Integer from 1 to 2147483647 | 300 | How long idle pods beyond the standby count wait before they are reclaimed |
| **Session TTL (s)** | Integer from 1 to 2147483647 | 60 | How long a session stays idle before its slot is released |
| **Message Timeout (s)** | Integer from 1 to 2147483647 | 600 | Maximum wait for a single message |
| **Gateway Ready Probe Timeout (s)** | Integer from 1 to 2147483647 | 300 | Maximum wait for a new Pod to become ready. Exceeding it fails the launch |
| **Gateway Ready Probe Poll Interval (s)** | Integer from 1 to 2147483647 | 2 | Polling interval while waiting for a new Pod. Smaller values detect readiness sooner |

## Typical Scenarios

| Scenario | Suggestion |
| ---- | ---- |
| Trial or small-scale use | Keep the defaults. No resource is used when there is no request, and the first message is a little slower because a Pod has to be started |
| Fast response at peak hours | Set Min Idle Pods to 1–2 to keep standby pods during peak hours |
| Lowest cost first | Keep Min Idle Pods at 0 and reduce Idle Pod TTL (s) as appropriate. Trade the wait of the first message for resource usage |
| High concurrency | Increase Scope Concurrency based on the concurrency estimate. If needed, increase Per-Pod Concurrency Limit as well, and make sure the cluster resources match the CPU and memory limits of the containers |

## Notes

- The capacity ceiling is determined by the two concurrency parameters together and is bounded by the actual resources of the cluster. Before you tune, check the node headroom and the resource limits in the container template.
- Reclaim only targets idle Pods. A Pod that is handling a session is not reclaimed.
- Modifying a runtime template rebuilds the Pods of the related instance pools (existing sessions are not affected). Repeated changes within a short time may be temporarily rejected by the capacity protection. Make changes during off-peak hours.
