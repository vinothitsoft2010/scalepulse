variable "aws_region" {
  type        = string
  description = "AWS region for the ScalePulse development network."
  default     = "us-west-2"
}

variable "name" {
  type        = string
  description = "Prefix for created network resources."
  default     = "scalepulse"
}

variable "vpc_cidr" {
  type        = string
  description = "IPv4 CIDR range for the VPC."
  default     = "10.40.0.0/16"
}

variable "az_count" {
  type        = number
  description = "Number of availability zones for the subnet layout."
  default     = 2

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be between 2 and 3."
  }
}

variable "enable_nat_gateway" {
  type        = bool
  description = "Create one NAT gateway per AZ. NAT gateways incur hourly and data-processing charges."
  default     = false
}
