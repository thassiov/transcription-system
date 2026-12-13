terraform {
  # Connection string from the PG_CONN_STR environment variable.
  backend "pg" {
    schema_name = "echo"
  }
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.97.1"
    }
  }
}

locals {
  svc = yamldecode(file("${path.module}/../service.yml"))
}

variable "image_tag" { type = string }
variable "pve_password" { sensitive = true }
variable "ssh_private_key_path" { type = string }

provider "proxmox" {
  endpoint = "https://${local.svc.pve_ip}:8006/"
  username = "root@pam"
  password = var.pve_password
  insecure = true

  ssh {
    agent       = false
    private_key = file(var.ssh_private_key_path)
    node {
      name    = local.svc.pve_node
      address = local.svc.pve_ip
    }
  }
}

# The shared module from grid-deploy-lib, cloned into deploy/pipeline/.lib by the workflow.
module "service" {
  source    = "../.lib/terraform/modules/oci-container"
  svc       = local.svc
  image_tag = var.image_tag
}
