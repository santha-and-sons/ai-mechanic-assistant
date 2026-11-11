"""CDK entry point. Account 715948498594, region ap-southeast-2 (Sydney).

Stacks:
- MechanicData:     the dev data bucket (created by hand, imported into CloudFormation).
- MechanicTransfer: a temporary EC2 box that pulls torrent datasets straight into S3.
                    Deploy only for a transfer run, then destroy it.
- MechanicIndex:    role for Bedrock batch embedding jobs.
- MechanicApp:      the web app + API Lambda (Function URL).
"""

import aws_cdk as cdk

from stacks.app import AppStack
from stacks.data import DataStack
from stacks.index import IndexStack
from stacks.transfer import TransferStack

ENV = cdk.Environment(account="715948498594", region="ap-southeast-2")

app = cdk.App()
# CliCredentialsStackSynthesizer needs no `cdk bootstrap`: templates carry no assets.
synth = lambda: cdk.CliCredentialsStackSynthesizer()

data = DataStack(app, "MechanicData", env=ENV, synthesizer=synth())
TransferStack(app, "MechanicTransfer", bucket_name=data.bucket_name, env=ENV, synthesizer=synth())
IndexStack(app, "MechanicIndex", bucket_name=data.bucket_name, env=ENV, synthesizer=synth())
# Has a container image asset: needs `cdk bootstrap` (staging bucket + ECR repo) once.
AppStack(app, "MechanicApp", bucket_name=data.bucket_name, env=ENV, synthesizer=synth())

cdk.Tags.of(app).add("project", "ai-mechanic-assistant")
cdk.Tags.of(app).add("env", "dev")
app.synth()
