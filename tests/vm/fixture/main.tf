# One node per state, as a caller's chain of two ansible-role runs: infra.k3s.host,
# then infra.k3s.k3s. The VM itself is created by Vagrant
# (tests/vm/vagrant/Vagrantfile) before tofu runs, so no provider is needed.
# The VMs reach each other and the runner directly on the vagrant-libvirt
# management network. Host keys are not checked: every stand is a new VM.

terraform {
  required_version = ">= 1.9.0"
}

# Early-evaluated in the module source (OpenTofu >= 1.8): ansible-role v1.0.0.
# The test passes it from K3SB_ANSIBLE_ROLE_SOURCE, so no repository host is
# committed here.
variable "ansible_role_source" {
  type = string
}

# This working tree (an absolute path), the collection both runs install.
variable "collection_source" {
  type = string
}

variable "name_suffix" {
  type = string
}

variable "host" {
  description = "IPv4 of the stand VM, from its libvirt DHCP lease."
  type        = string
}

variable "host_generation" {
  description = "Stable machine identity of the VM (its libvirt domain name)."
  type        = string
}

variable "node_type" {
  type    = string
  default = "initial"
}

# The head stand (another state), added to the k3s run's inventory as `head`.
variable "head" {
  type = object({
    host = string
    user = string
  })
  default = null
}

variable "k3s_version" {
  type = string
}

variable "readiness_timeout" {
  type    = string
  default = "5m"
}

variable "ssh_private_key_file" {
  type = string
}

variable "authorized_keys" {
  type = list(string)
}

variable "firewall_mode" {
  type    = string
  default = "managed"
}

variable "api_trusted_cidrs" {
  type    = list(string)
  default = []
}

locals {
  node = {
    address              = var.host
    user                 = "ops"
    ssh_private_key_file = var.ssh_private_key_file
  }
  head = var.head == null ? {} : {
    head = {
      address              = var.head.host
      user                 = var.head.user
      ssh_private_key_file = var.ssh_private_key_file
    }
  }
}

module "host" {
  source = var.ansible_role_source

  collection     = { source = var.collection_source }
  playbook       = "infra.k3s.host"
  hosts          = { node = local.node }
  limit          = ["node"]
  host_key_check = false
  generation     = var.host_generation
  vars = {
    node_type         = var.node_type
    bootstrap_user    = "vagrant"
    authorized_keys   = var.authorized_keys
    firewall_mode     = var.firewall_mode
    api_trusted_cidrs = var.api_trusted_cidrs
    cluster_cidrs     = ["10.42.0.0/16", "10.43.0.0/16"]
  }
}

module "k3s" {
  source = var.ansible_role_source

  collection     = { source = var.collection_source }
  playbook       = "infra.k3s.k3s"
  hosts          = merge({ node = local.node }, local.head)
  limit          = ["node"]
  host_key_check = false
  generation     = var.host_generation
  vars = merge(
    {
      node_type         = var.node_type
      bootstrap_user    = "vagrant"
      k3s_version       = var.k3s_version
      readiness_timeout = var.readiness_timeout
    },
    var.head == null ? {} : { head = "head" },
  )

  depends_on = [module.host]
}

output "host" {
  value = var.host
}

output "instance_name" {
  value = var.host_generation
}
