output "vpc_id" {
  value = aws_vpc.this.id
}

output "availability_zones" {
  value = local.availability_zones
}

output "public_subnet_ids" {
  value = [for subnet in aws_subnet.public : subnet.id]
}

output "private_subnet_ids" {
  value = [for subnet in aws_subnet.private : subnet.id]
}
