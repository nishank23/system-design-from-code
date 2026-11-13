resource "aws_db_instance" "main" {
  instance_class    = "db.t3.medium"
  allocated_storage = 100
}

resource "aws_ecs_service" "api" {
  desired_count = 2
}
