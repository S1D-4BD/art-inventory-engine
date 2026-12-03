import json
from pathlib import Path


def load_state(location):
    # load the state from a local file or an S3 location, return a default state if not found
    if not location:
        return {"sent": {}}
    if location.startswith("s3://"):
        import boto3
        bucket, key = location[5:].split("/", 1)
        try:
            return json.loads(boto3.client("s3").get_object(Bucket=bucket, Key=key)["Body"].read())
        except Exception as error:
            if "NoSuchKey" in str(error):
                return {"sent": {}}
            raise
    path = Path(location)
    if path.exists():
        return json.loads(path.read_text())
    return {"sent": {}}


def save_state(location, state):
    # save the state to a local file or an S3 location
    if not location:
        return
    text = json.dumps(state, indent=2, default=str)
    if location.startswith("s3://"):
        import boto3
        bucket, key = location[5:].split("/", 1)
        boto3.client("s3").put_object(Bucket=bucket, Key=key, Body=text.encode())
    else:
        Path(location).write_text(text)


def alert_key(lot, inventory_row):
    # generate a unique key for an alert based on the lot and inventory row
    return f"{lot['transaction_id']}:{inventory_row['inv_id']}"
