variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "project" {
  type    = string
  default = "insurtech"
}

variable "env" {
  type    = string
  default = "dev"
}

variable "state_bucket" {
  description = "Terraform state bucket (TF_STATE_BUCKET), used to read the platform layer's outputs."
  type        = string
}

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

# ---------------- MongoDB Atlas ----------------
variable "enable_atlas" {
  description = "Create the MongoDB Atlas free cluster (needs ATLAS_ORG_ID + service account secrets)."
  type        = bool
  default     = true
}

variable "atlas_org_id" {
  description = "MongoDB Atlas organization id."
  type        = string
  default     = ""
}

variable "atlas_region" {
  description = "Atlas region name for the free cluster; match the AWS region."
  type        = string
  default     = "AP_SOUTHEAST_2"
}

# ---------------- Generators ----------------
variable "image_tag" {
  description = "Generator image tag in ECR (git SHA or latest)."
  type        = string
  default     = "latest"
}

variable "generators" {
  description = "Which simulators run, and how fast (events or operations per second)."
  type = map(object({
    enabled    = bool
    rate_per_s = number
  }))
  default = {
    policy-admin    = { enabled = true, rate_per_s = 2 }
    claims-app      = { enabled = true, rate_per_s = 1 }
    telematics      = { enabled = true, rate_per_s = 50 }
    payment-gateway = { enabled = true, rate_per_s = 5 }
    bordereaux      = { enabled = true, rate_per_s = 1 }
  }
}

variable "chaos" {
  description = "Delivery chaos shared by the streaming generators (see generators/README.md)."
  type        = map(number)
  default = {
    out_of_order_pct = 5
    max_disorder_s   = 90
    late_pct         = 1
    late_delay_s     = 600
    duplicate_pct    = 2
    fraud_pct        = 4
  }
}

variable "bordereaux_period_s" {
  description = "One broker 'day' compressed into this many seconds."
  type        = number
  default     = 900
}

# ---------------- Kafka / CDC ----------------
variable "debezium_version" {
  description = "Debezium connector version packaged by scripts/build-connect-plugins.sh."
  type        = string
  default     = "2.7.4.Final"
}

variable "enable_cdc_monitor" {
  description = "Run the CDC monitor (tails Debezium topics, reports counts and CDC lag)."
  type        = bool
  default     = true
}
