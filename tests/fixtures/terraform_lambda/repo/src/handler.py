import json
import uuid

import boto3

table = boto3.resource("dynamodb").Table("events")


def handle(event, context):
    item = {"id": str(uuid.uuid4()), "body": json.dumps(event)}
    table.put_item(Item=item)
    return {"statusCode": 202, "body": item["id"]}
