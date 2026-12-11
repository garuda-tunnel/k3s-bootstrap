# Caller composition for test_cluster.py: one `initial` hub and two agents, each a
# chain of two ansible-role runs (infra.k3s.host, then infra.k3s.k3s). The agents'
# k3s runs join through the inventory host `hub` and run in parallel after the
# hub's. The VMs exist before tofu runs (Vagrant, one per stand).

terraform {
  required_version = ">= 1.9.0"
}

# Early-evaluated in the module source (OpenTofu >= 1.8): ansible-role v1.0.0,
# passed from K3SB_ANSIBLE_ROLE_SOURCE.
variable "ansible_role_source" {
  type = string
}

# This working tree (an absolute path), the collection every run installs.
variable "collection_source" {
  type = string
}

variable "hub" {
  type = object({ host = string, host_generation = string })
}

variable "agents" {
  type = map(object({ host = string, host_generation = string }))
}

variable "k3s_version" {
  type = string
}

variable "ssh_private_key_file" {
  type = string
}

variable "authorized_keys" {
  type = list(string)
}

variable "api_trusted_cidrs" {
  type = list(string)
}

locals {
  # The inventory entry of every node; the permanent SSH user is ops.
  hub = { address = var.hub.host, user = "ops", ssh_private_key_file = var.ssh_private_key_file }
  agents = {
    for name, agent in var.agents :
    name => { address = agent.host, user = "ops", ssh_private_key_file = var.ssh_private_key_file }
  }

  host_vars = {
    bootstrap_user  = "vagrant"
    authorized_keys = var.authorized_keys
    cluster_cidrs   = ["10.42.0.0/16", "10.43.0.0/16"]
    # Every node host of the composition, hub and agents alike; a /128 for
    # IPv6 addresses, a /32 for IPv4. Listing a node's own address is
    # harmless and keeps the derivation one expression.
    node_trusted_cidrs = [
      for host in concat([var.hub.host], [for agent in values(var.agents) : agent.host]) :
      "${host}/${strcontains(host, ":") ? 128 : 32}"
    ]
  }
  k3s_vars = {
    bootstrap_user = "vagrant"
    k3s_version    = var.k3s_version
  }
}

module "hub_host" {
  source = var.ansible_role_source

  collection     = { source = var.collection_source }
  playbook       = "infra.k3s.host"
  hosts          = { hub = local.hub }
  host_key_check = false
  generation     = var.hub.host_generation
  vars           = merge(local.host_vars, { node_type = "initial", api_trusted_cidrs = var.api_trusted_cidrs })
}

module "hub_k3s" {
  source = var.ansible_role_source

  collection     = { source = var.collection_source }
  playbook       = "infra.k3s.k3s"
  hosts          = { hub = local.hub }
  host_key_check = false
  generation     = var.hub.host_generation
  vars           = merge(local.k3s_vars, { node_type = "initial" })

  depends_on = [module.hub_host]
}

module "agent_host" {
  source   = var.ansible_role_source
  for_each = local.agents

  collection     = { source = var.collection_source }
  playbook       = "infra.k3s.host"
  hosts          = { (each.key) = each.value }
  host_key_check = false
  generation     = var.agents[each.key].host_generation
  vars           = merge(local.host_vars, { node_type = "agent" })
}

module "agent_k3s" {
  source   = var.ansible_role_source
  for_each = local.agents

  collection     = { source = var.collection_source }
  playbook       = "infra.k3s.k3s"
  hosts          = { (each.key) = each.value, hub = local.hub }
  limit          = [each.key]
  host_key_check = false
  generation     = var.agents[each.key].host_generation
  vars           = merge(local.k3s_vars, { node_type = "agent", head = "hub" })

  depends_on = [module.agent_host, module.hub_k3s]
}
