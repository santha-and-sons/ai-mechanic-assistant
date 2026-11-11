"""The web app + API: one arm64 Lambda (container image) behind a Function URL.

Nothing runs between requests: no API Gateway, NAT, database or server. The Lambda reads
the LanceDB index and LEMON pages straight from S3 and calls Bedrock (Titan for query
vectors, Claude for answers). Optionally the API sits behind a shared password stored as
a SecureString in Parameter Store (off by default for now; turn on with -c appPassword=on
after creating it):

    aws ssm put-parameter --name /mechanic/app-password --type SecureString --value '<password>'

Context: indexName (default slice_v1), chatModelId, embedModelId, appPassword (on/off).
"""

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

RAG_DIR = Path(__file__).resolve().parents[2] / "rag"
PASSWORD_PARAM = "/mechanic/app-password"


class AppStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, bucket_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        index_name = self.node.try_get_context("indexName") or "slice_v1"
        chat_model = self.node.try_get_context("chatModelId") or "au.anthropic.claude-haiku-5-5"
        embed_model = self.node.try_get_context("embedModelId") or "amazon.titan-embed-text-v2:0"
        # Turn the password back on before Bedrock answers are live (a public URL can run up a bill):
        #   cdk deploy MechanicApp -c appPassword=on
        require_password = (self.node.try_get_context("appPassword") or "off") == "on"
        bucket_arn = f"arn:aws:s3:::{bucket_name}"

        fn = lambda_.DockerImageFunction(
            self,
            "Api",
            code=lambda_.DockerImageCode.from_image_asset(str(RAG_DIR), platform=ecr_assets.Platform.LINUX_ARM64),
            architecture=lambda_.Architecture.ARM_64,
            memory_size=3008,
            ephemeral_storage_size=cdk.Size.gibibytes(2),
            timeout=cdk.Duration.seconds(60),
            log_group=logs.LogGroup(self, "ApiLogs", retention=logs.RetentionDays.TWO_WEEKS,
                                    removal_policy=cdk.RemovalPolicy.DESTROY),
            environment={
                "DB_URI": f"s3://{bucket_name}/indexes/{index_name}",
                "LEMON_PAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/pages.mtbl",
                "LEMON_IMAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/images.mtbl",
                "MECHANIC_MTBL_INDEX_S3": f"s3://{bucket_name}/indexes/mtbl-index/",
                # Empty = no password (fine while the app only has test data and Bedrock is off).
                "APP_PASSWORD_PARAM": PASSWORD_PARAM if require_password else "",
                # LanceDB's Rust S3 client otherwise probes EC2 instance metadata (absent in
                # Lambda) before using the function's credentials: ~45 s on cold start.
                "AWS_EC2_METADATA_DISABLED": "true",
                "CHAT_MODEL_ID": chat_model,
                "EMBED_MODEL_ID": embed_model,
            },
        )
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject"],
            resources=[f"{bucket_arn}/indexes/*", f"{bucket_arn}/raw/lemon-manuals/lemon/*"]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["indexes/*"]}}))
        # Cross-region (au.) inference profiles need both the profile and the underlying models.
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"],
            resources=[
                "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2*",
                "arn:aws:bedrock:*::foundation-model/anthropic.claude-*",
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/*",
            ]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameter"],
            resources=[f"arn:aws:ssm:{self.region}:{self.account}:parameter{PASSWORD_PARAM}"]))

        url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)
        cdk.CfnOutput(self, "AppUrl", value=url.url)
        cdk.CfnOutput(self, "FunctionName", value=fn.function_name)
