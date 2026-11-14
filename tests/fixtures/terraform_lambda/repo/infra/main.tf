terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

resource "aws_lambda_function" "ingest" {
  function_name                  = "ingest"
  role                           = var.lambda_role_arn
  handler                        = "handler.handle"
  runtime                        = "python3.12"
  filename                       = "build/ingest.zip"
  timeout                        = 10
  memory_size                    = 256
  reserved_concurrent_executions = 50
}

resource "aws_dynamodb_table" "events" {
  name           = "events"
  billing_mode   = "PROVISIONED"
  read_capacity  = 5
  write_capacity = 25
  hash_key       = "id"

  attribute {
    name = "id"
    type = "S"
  }
}
