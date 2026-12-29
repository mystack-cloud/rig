# Real E2E Test Suite for Hetzner S3-Compatible Storage

## Overview

This document explains how to run the real end-to-end test suite for Hetzner S3-compatible storage. The current implementation is in simulation mode but demonstrates the expected behavior.

## Current Implementation Status

The storage operations in `src/cli/storage.py` are currently in simulation mode to demonstrate the interface. To make them work with real Hetzner services, the following changes are needed:

### Missing Components

1. **S3 Client Integration**: Need to use boto3 or similar library to connect to Hetzner Object Storage
2. **Authentication Flow**: Implement proper Hetzner Cloud token authentication
3. **Credential Management**: Handle temporary S3 credentials generation
4. **Real API Calls**: Replace simulation logic with actual Hetzner API calls

## How to Fix and Run Real Tests

### 1. Install Required Dependencies

```bash
pip install boto3
```

### 2. Update Storage Implementation

Replace the simulation methods in `src/cli/storage.py` with actual Hetzner Object Storage calls:

```python
import boto3
from botocore.exceptions import ClientError


def create_bucket(self, bucket_name: str) -> bool:
    """Create a new bucket using Hetzner Object Storage"""
    try:
        # Initialize S3 client with Hetzner endpoint
        s3_client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.hetzner_token,  # This would be handled by Hetzner
            aws_secret_access_key=self.hetzner_token,  # This would be handled by Hetzner
        )
        s3_client.create_bucket(Bucket=bucket_name)
        print(f"Bucket '{bucket_name}' created successfully")
        return True
    except ClientError as e:
        print(f"Error creating bucket: {e}")
        return False


# Similar implementations for other methods...
```

### 3. Test Environment Setup

Ensure your `.env` file contains:
```bash
HETZNER_CLOUD_API_TOKEN=your_actual_hetzner_token_here
```

### 4. Run the Real Test

```bash
./real_e2e_test.sh
```

## What the Real Implementation Should Do

1. **Authentication**: Use Hetzner Cloud token to authenticate
2. **Credential Generation**: Generate temporary S3 credentials via Hetzner API
3. **Storage Operations**: Perform actual bucket/object operations
4. **Security**: Show S3 credentials only once during generation
5. **Cleanup**: Properly delete test resources

## Expected Test Flow

1. Create a unique test bucket
2. Upload a test file to the bucket
3. List objects in the bucket
4. Download the file to verify
5. Delete the object
6. Delete the bucket
7. Test shared state operations
8. Cleanup all resources

## Security Features

- S3 credentials shown only once during generation
- Credentials handled by Hetzner's secure infrastructure
- Token-based authentication with Hetzner Cloud
## AWS

`tests/test_real_e2e_aws.py` runs against a real AWS account and creates billed resources (an S3 bucket, and a `t4g.nano` instance with a key pair and security group, all deleted at the end). The AWS profile comes from `RIG_AWS_TEST_PROFILE`, else `RIG_AWS_PROFILE`; with neither set it uses the local `remote-development-environments-dev` profile if present. An ambient `AWS_PROFILE` is ignored on purpose, so a shell pointed at another account never gets test resources. In CI there is no profile: leave them all unset (or set `RIG_AWS_TEST_PROFILE=` empty) and export `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN` (or use OIDC); the region comes from `RIG_AWS_TEST_REGION`, `RIG_AWS_REGION`, `AWS_REGION` or `AWS_DEFAULT_REGION` (default `eu-central-1`). It skips when no working credentials are found.

```bash
aws sso login --profile cloudmaker          # the profile assumes a role through this SSO session
uv run pytest tests/test_real_e2e_aws.py -m e2e    # its own process, like the other real-API tests
RIG_AWS_TEST_SNAPSHOT=1 uv run pytest tests/test_real_e2e_aws.py -m e2e   # also builds and deletes an AMI (slow)
```

If a run is interrupted, look for leftovers named `rig-e2e-*` (instances, key pairs, security groups, `rig-e2e-*-state` buckets, AMIs) and delete them.
