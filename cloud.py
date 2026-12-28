"""Optional copy of trade records in DynamoDB. The local JSON files stay the main copy.
Uses the server's IAM role: no AWS keys in .env."""
import json, os
from decimal import Decimal
import dataset, history
from logs_setup import log

SENT = set()


def backup():
    name = os.getenv("DYNAMO_TABLE")
    if not name:
        return
    items = [("TRADE", f"{t['date']}#{t['order_id']}#{t['fill_id']}", t) for t in history.load()]
    items += [("SIGNAL", f"{s['date']}#{s['time']}#{s['stock']}", s)
              for s in dataset.load("angel_signals.json", [])]
    new = [i for i in items if (i[0], i[1]) not in SENT]
    if not new:
        return
    import boto3
    table = boto3.resource("dynamodb", region_name=os.getenv("AWS_REGION", "ap-south-1")).Table(name)
    for pk, sk, data in new:
        table.put_item(Item={**json.loads(json.dumps(data), parse_float=Decimal), "pk": pk, "sk": sk})
        SENT.add((pk, sk))
    log.info("Backed up %d records to DynamoDB", len(new))
