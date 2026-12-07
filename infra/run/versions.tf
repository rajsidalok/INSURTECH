# Run layer: everything that costs money by the hour. Created for an end-to-end run and
# destroyed afterwards (by run-layer / destroy-all workflows, or the hourly cost-sweeper).
terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.12"
    }
    mongodbatlas = {
      source  = "mongodb/mongodbatlas"
      version = "~> 2.2"
    }
  }

  backend "s3" {
    key          = "run/terraform.tfstate"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      project    = var.project
      layer      = "run"
      env        = var.env
      managed_by = "terraform"
      repo       = "rajsidalok/INSURTECH"
    }
  }
}

# Auth via env: MONGODB_ATLAS_CLIENT_ID / MONGODB_ATLAS_CLIENT_SECRET (Atlas service account).
provider "mongodbatlas" {}

# Outputs of the persistent layer (buckets, ECR repos, log groups, alerts topic).
data "terraform_remote_state" "platform" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "platform/terraform.tfstate"
    region = var.region
  }
}

locals {
  platform = data.terraform_remote_state.platform.outputs
  name     = var.project
}
