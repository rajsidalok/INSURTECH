variable "region" {
  description = "AWS region for everything in this project."
  type        = string
  default     = "ap-southeast-2" # new-style AWS accounts are pinned to one region
}

variable "project" {
  description = "Name prefix and cost-allocation tag."
  type        = string
  default     = "insurtech"
}

variable "env" {
  description = "Environment name."
  type        = string
  default     = "dev"
}

variable "alert_email" {
  description = "Email that receives ops alarms and fraud alerts (SNS asks you to confirm once)."
  type        = string
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention. Logs outlive each run so you can inspect them afterwards."
  type        = number
  default     = 14
}

variable "generators" {
  description = "Source simulators, one container image each."
  type        = list(string)
  default     = ["policy-admin", "claims-app", "telematics", "payment-gateway", "bordereaux"]
}
