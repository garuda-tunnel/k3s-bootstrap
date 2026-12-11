# Caller composition for tests/container/test_chain_apply.py: ansible-role runs
# infra.k3s.host from this working tree against one `initial` node in a
# container. The managed firewall is off (the container is not a supported
# firewall host) and the host key is not checked (an ephemeral container key).
terraform {
  required_version = ">= 1.9.0"
}

# Early-evaluated in the module source (OpenTofu >= 1.8): ansible-role v1.0.0,
# for example git::file:///<checkout>?ref=v1.0.0. The test passes it from
# K3SB_ANSIBLE_ROLE_SOURCE, so no repository host is committed here.
variable "ansible_role_source" {
  type = string
}

variable "collection_source" {
  type = string
}

variable "port" {
  type = number
}

variable "generation" {
  type = string
}

variable "ssh_private_key_file" {
  type = string
}

variable "authorized_keys" {
  type = list(string)
}

module "node" {
  source = var.ansible_role_source

  collection = { source = var.collection_source }
  playbook   = "infra.k3s.host"
  hosts = {
    node = {
      address              = "127.0.0.1"
      port                 = var.port
      user                 = "moduleapply"
      ssh_private_key_file = var.ssh_private_key_file
    }
  }
  limit          = ["node"]
  host_key_check = false
  generation     = var.generation
  vars = {
    node_type            = "initial"
    authorized_keys      = var.authorized_keys
    firewall_mode        = "off"
    grow_root_filesystem = false # the container root is an overlay, not a partition
  }
}
