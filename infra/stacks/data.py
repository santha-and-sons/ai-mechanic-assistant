"""Dev data bucket.

The bucket was created by hand on 2026-11-04 and imported into this stack.
Properties here must match the live bucket exactly for the import to succeed;
change them only through a normal stack update afterwards.

Layout (prefixes):
  raw/<dataset>/...   untouched source datasets (CHARM, LEMON, OEM PDFs)
  units/...           normalised source units (page/article text + anchors)
  pages/...           rendered page images (WebP)
  indexes/...         LanceDB index files, one folder per manual edition
"""

import aws_cdk as cdk
from aws_cdk import aws_s3 as s3
from constructs import Construct

BUCKET_NAME = "pradeepsanbuilds-mechanic-dev-715948498594"
# Pages allowed to post uploaded manuals straight to uploads/ (presigned forms; see app.py):
# the MechanicApp Function URL and the local dev server. Update if the Function URL changes.
UPLOAD_ORIGINS = ["https://uuh7l2ygtlpatgzao4jqhcnswq0rmamw.lambda-url.ap-southeast-2.on.aws",
                  "http://localhost:8008"]


class DataStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.bucket_name = BUCKET_NAME

        bucket = s3.CfnBucket(
            self,
            "DevBucket",
            bucket_name=BUCKET_NAME,
            versioning_configuration=s3.CfnBucket.VersioningConfigurationProperty(status="Enabled"),
            bucket_encryption=s3.CfnBucket.BucketEncryptionProperty(
                server_side_encryption_configuration=[
                    s3.CfnBucket.ServerSideEncryptionRuleProperty(
                        bucket_key_enabled=True,
                        server_side_encryption_by_default=s3.CfnBucket.ServerSideEncryptionByDefaultProperty(
                            sse_algorithm="AES256"
                        ),
                    )
                ]
            ),
            public_access_block_configuration=s3.CfnBucket.PublicAccessBlockConfigurationProperty(
                block_public_acls=True,
                ignore_public_acls=True,
                block_public_policy=True,
                restrict_public_buckets=True,
            ),
            ownership_controls=s3.CfnBucket.OwnershipControlsProperty(
                rules=[s3.CfnBucket.OwnershipControlsRuleProperty(object_ownership="BucketOwnerEnforced")]
            ),
            cors_configuration=s3.CfnBucket.CorsConfigurationProperty(cors_rules=[
                s3.CfnBucket.CorsRuleProperty(id="manual-uploads", allowed_methods=["POST"], allowed_origins=UPLOAD_ORIGINS,
                                              allowed_headers=["*"], max_age=3000)]),
            lifecycle_configuration=s3.CfnBucket.LifecycleConfigurationProperty(
                rules=[
                    s3.CfnBucket.RuleProperty(
                        id="expire-old-versions-30d",
                        status="Enabled",
                        prefix="",
                        noncurrent_version_expiration=s3.CfnBucket.NoncurrentVersionExpirationProperty(
                            noncurrent_days=30
                        ),
                        abort_incomplete_multipart_upload=s3.CfnBucket.AbortIncompleteMultipartUploadProperty(
                            days_after_initiation=7
                        ),
                    )
                ]
            ),
        )
        # Never delete the data bucket with the stack.
        bucket.apply_removal_policy(cdk.RemovalPolicy.RETAIN)

        cdk.CfnOutput(self, "BucketName", value=BUCKET_NAME)
