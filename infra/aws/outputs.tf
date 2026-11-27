output "vpc_id" {
  value       = module.network.vpc_id
  description = "ScalePulse VPC ID."
}

output "availability_zones" {
  value       = module.network.availability_zones
  description = "Availability zones used by the network module."
}

output "public_subnet_ids" {
  value       = module.network.public_subnet_ids
  description = "Public subnet IDs, intended for public load balancers only."
}

output "private_subnet_ids" {
  value       = module.network.private_subnet_ids
  description = "Private subnet IDs for application/data workloads."
}
