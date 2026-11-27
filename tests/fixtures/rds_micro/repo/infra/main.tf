resource "aws_db_instance" "app" {
  identifier        = "items"
  engine            = "postgres"
  engine_version    = "16.4"
  instance_class    = "db.t4g.micro"
  allocated_storage = 20
  username          = "items"
  password          = var.db_password
}

resource "aws_ecs_service" "api" {
  name          = "items-api"
  desired_count = 1
}
