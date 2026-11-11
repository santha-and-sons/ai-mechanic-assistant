"""Indexing resources: the role Bedrock batch inference uses to read inputs and write vectors.

Batch embedding jobs (rag/src/mechanic_rag/embed.py) read
s3://<bucket>/embeddings/<slice>/input/*.jsonl and write .../output/. The role is only
assumable by Bedrock from this account.
"""

import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from constructs import Construct


class IndexStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, bucket_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        bucket_arn = f"arn:aws:s3:::{bucket_name}"

        role = iam.Role(
            self,
            "BedrockBatchRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock:{self.region}:{self.account}:model-invocation-job/*"},
                },
            ),
            description="Bedrock batch inference: read embeddings/*/input, write embeddings/*/output",
        )
        role.add_to_policy(iam.PolicyStatement(
            actions=["s3:GetObject"], resources=[f"{bucket_arn}/embeddings/*"]))
        role.add_to_policy(iam.PolicyStatement(
            actions=["s3:PutObject"], resources=[f"{bucket_arn}/embeddings/*/output/*"]))
        role.add_to_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["embeddings/*"]}}))

        self.batch_role_arn = role.role_arn
        cdk.CfnOutput(self, "BedrockBatchRoleArn", value=role.role_arn)
