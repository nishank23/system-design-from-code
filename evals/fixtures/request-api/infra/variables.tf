variable "project" { type = string }
variable "region" {
  type    = string
  default = "us-central1"
}
variable "image" { type = string }
variable "max_instances" {
  type    = number
  default = 2
}
variable "container_concurrency" {
  type    = number
  default = 80
}
variable "db_pool_size" {
  type    = number
  default = 5
}
variable "db_tier" {
  type    = string
  default = "db-custom-2-7680"
}
variable "db_max_connections" {
  type    = number
  default = 100
}
variable "db_disk_size_gb" {
  type    = number
  default = 50
}
