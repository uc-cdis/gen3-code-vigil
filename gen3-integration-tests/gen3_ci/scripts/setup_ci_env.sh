#!/bin/bash

# This script helps setup the gen3-helm env for running intergration tests.
# It contains 3 blocks, test-env-setup, service-env-setup and manifest-env-setup.

# Inputs:
# namespace - namespace aginst which env is setup
# setup_type - type of setup being performed
# helm_branch - gen3 helm branch to bring up the env

# set -euo pipefail  # TODO enable once errors in this file are fixed

namespace="$1"
setup_type="$2"
helm_branch="$3"
ci_default_manifest_dir="$4"
ci_default_manifest_values_yaml="${ci_default_manifest_dir}/values.yaml"
ci_default_manifest_portal_yaml="${ci_default_manifest_dir}/portal.yaml"
master_values_yaml="master_values.yaml"

touch $master_values_yaml

for file in "$ci_default_manifest_dir"/*.yaml; do
  if [[ -f "$file" ]]; then
    echo "" >> "$master_values_yaml"
    cat "$file" >> "$master_values_yaml"
  fi
done

# Move the combined file to values.yaml
mv "$master_values_yaml" "$ci_default_manifest_values_yaml"

if [ "$setup_type" == "test-env-setup" ] ; then
    # If PR is under test repository, then do nothing
    echo "Setting Up Test PR Env..."
    echo "Explicitly enabling gen3-workflow service for test PR env setup"
    yq eval ".gen3-workflow.enabled = true" -i "$ci_default_manifest_values_yaml"

elif [ "$setup_type" == "service-env-setup" ]; then
    # If PR is under a service repository, then update the image for the given service
    echo "Setting Up Service PR Env..."
    # Inputs:
    # service_name - name of service against which PR is run
    # image_name - name of the quay image for the service PR
    service_name="$5"
    image_name="$6"
    service_values_block=$(yq eval ".${service_name} // \"key not found\"" "$ci_default_manifest_values_yaml")
    echo "Looking for '$service_name' (tag '$image_name') in ci_default_manifest_values_yaml. Result: $service_values_block"
    if [ "$service_values_block" != "key not found" ]; then
        echo "Key '$service_name' found in \"$ci_default_manifest_values_yaml.\""
        if [[ "$service_name" == "etl" ]]; then
          yq eval ".${service_name}.image.tube.tag = \"${image_name}\"" -i "$ci_default_manifest_values_yaml"
        elif [[ "$service_name" == "funnel" ]]; then
          yq eval ".${service_name}.funnel.image.tag = \"${image_name}\"" -i "$ci_default_manifest_values_yaml"
        else
          if [[ "$service_name" == "gen3-workflow" ]]; then
            echo "Found gen3-workflow service, explicitly enabling it in values.yaml"
            yq eval ".${service_name}.enabled = true" -i "$ci_default_manifest_values_yaml"
          fi
          yq eval ".${service_name}.image.tag = \"${image_name}\"" -i "$ci_default_manifest_values_yaml"
        fi
    elif [[ "$service_name" == *data-commons* || "$service_name" == "commons-frontend-app" ]]
    then
        echo "Found a frontend framework based repo '$service_name'"
        if [[ "$CI_ENV" == "gen3ff" ]]; then
          if [[ "$REPO" == "commons-frontend-app" ]]; then
            yq eval ".frontend-framework.image.tag = \"${image_name}_test\"" -i "$ci_default_manifest_values_yaml"
          else
            yq eval ".frontend-framework.image.tag = \"${image_name}\"" -i "$ci_default_manifest_values_yaml"
          fi
          repository=$(yq eval ".frontend-framework.image.repository // \"key not found\"" "$ci_default_manifest_values_yaml")
          yq eval ".frontend-framework.image.repository = \"${repository%/*}/$service_name\"" -i "$ci_default_manifest_values_yaml"
        fi
    else
        echo "Key '$service_name' not found."
        # Skip image update for repos which dont need it
        skip_service_list=("gen3-client")
        raise_exception=true
        for ITEM in "${skip_service_list[@]}"; do
            if [[ "$ITEM" == "$service_name" ]]; then
                raise_exception=false
                echo "Key '$ITEM' found, but skipping service update as this service isnt a kubectl deployment"
                break
            fi
        done
        # Handle sowerConfig image updates
        mapfile -t sower_job_names < <(yq '.sower.sowerConfig[].name' "$ci_default_manifest_values_yaml")
        for ITEM in "${sower_job_names[@]}"; do
            if [[ "$ITEM" == *"$service_name"* ]]; then
                sed -i "s|\(image: .*/$ITEM:\).*|\1$image_name|" "$ci_default_manifest_values_yaml"
                raise_exception=false
                echo "Key '$ITEM' found, updated the image with '$image_name'"
                break
            fi
        done
        # Handle indexs3client image update
        if [[ "$service_name" == "indexs3client" ]]; then
            sed -i "s|\(indexing: .*/indexs3client:\).*|\1$image_name|" "$ci_default_manifest_values_yaml"
            raise_exception=false
            echo "Key indexs3client found, updated the image with '$image_name'"
            break
        fi
        if [[ "$raise_exception" == "true" ]]; then
            exit 1
        fi
    fi
elif [ "$setup_type" == "manifest-env-setup" ]; then
    # If PR is under a manifest repository, then update the yaml files as needed
    echo "Setting Up Manifest PR Env..."
    # Inputs:
    # ci_default_manifest - name of the folder containing default ci env configuration
    # target_manifest_path - name of the folder containing manifest env configuration

    target_manifest_path="${5}"
    echo "CI Default Env Configuration Folder Path: ${ci_default_manifest_dir}"
    echo "New Env Configuration Folder Path: ${target_manifest_path}"

    # Check if multiple yaml files are present and convert them into values.yaml
    new_manifest_values_file_path=$ci_default_manifest_dir/manifest_values.yaml
    git clone https://github.com/uc-cdis/gen3-helm.git gen3-helm-ci
    gen3_helm_values_file_path=gen3-helm-ci/helm/gen3/values.yaml
    for file in "$target_manifest_path"/*.yaml; do
      if [[ -f "$file" ]]; then
        echo >> "$new_manifest_values_file_path"
        cat "$file" >> "$new_manifest_values_file_path"
      fi
    done


    ####################################################################################
    # Update all AWS images to QUAY
    ####################################################################################
    # sed -i 's/[a-zA-Z0-9.-]*\.dkr\.ecr\.us-east-1\.amazonaws\.com\/gen3/quay.io\/cdis/g' $new_manifest_values_file_path

    ####################################################################################
    # Update ETL Block
    ####################################################################################
    etl_block=$(yq eval ".etl // \"key not found\"" $new_manifest_values_file_path)
    if [ "$etl_block" != "key not found" ]; then
        echo "Updating ETL Block"
        yq eval-all 'select(fileIndex == 0) * {"etl": select(fileIndex == 1).etl}' $ci_default_manifest_values_yaml $new_manifest_values_file_path -i
        yq eval ".etl.esEndpoint = \"gen3-elasticsearch-master\"" -i $ci_default_manifest_values_yaml
        yq eval-all 'select(fileIndex == 0) * {"etl": {"resources": select(fileIndex == 1).etl.resources}}' "$ci_default_manifest_values_yaml" "${ci_default_manifest_dir}/etl.yaml" -i
    fi

    ####################################################################################
    # Handle audit logging in fence
    ####################################################################################
    audit_disabled=$(yq eval '.audit.enabled == false' $new_manifest_values_file_path)
    if [[ $audit_disabled == "true" ]]; then
      echo "Audit service is not deployed, disabling fence audit logging"
      yq eval '.fence.FENCE_CONFIG_PUBLIC.ENABLE_AUDIT_LOGS.presigned_url = false' -i "$ci_default_manifest_values_yaml"
      yq eval '.fence.FENCE_CONFIG_PUBLIC.ENABLE_AUDIT_LOGS.login = false' -i "$ci_default_manifest_values_yaml"
    else
      echo "Audit service is deployed, enabling fence audit logging"
    fi

    ####################################################################################
    # Update PORTAL Block
    ####################################################################################
    portal_block=$(yq eval ".portal // \"key not found\"" $new_manifest_values_file_path)
    if [ "$portal_block" != "key not found" ]; then
        echo "Updating PORTAL Block"
        #yq -i '.portal.resources = load(env(ci_default_manifest) + "/values.yaml").portal.resources' $new_manifest_values_file_path
        yq eval-all 'select(fileIndex == 0) * {"portal": select(fileIndex == 1).portal}' $ci_default_manifest_values_yaml $new_manifest_values_file_path -i
        yq -i 'del(.portal.replicaCount)' $ci_default_manifest_values_yaml
        yq -i 'del(.portal.portalBuild)' $ci_default_manifest_values_yaml
        portal_custom_config_enabled=$(yq eval '.portal.customConfig.enabled == true' "$new_manifest_values_file_path")
        if [[ "$portal_custom_config_enabled" == "true" ]]; then
          echo "Found customConfig enabled for Portal. Updating repo and branch..."
          yq eval '.portal.customConfig.dir = strenv(SOURCE_CONFIG) + "/values/portal/"' -i "$ci_default_manifest_values_yaml"
          yq eval '.portal.customConfig.repo = "https://github.com/" + strenv(REPO_FN) + ".git"' -i "$ci_default_manifest_values_yaml"
          yq eval '.portal.customConfig.branch = strenv(BRANCH)' -i "$ci_default_manifest_values_yaml"
        else
          sed -i '/requiredCerts/d' "$ci_default_manifest_values_yaml"
          sed -i '/gaTrackingId/d' "$ci_default_manifest_values_yaml"
        fi
    fi

    ####################################################################################
    # Update Sower  Block
    ####################################################################################
    sower_block=$(yq eval ".sower // \"key not found\"" $new_manifest_values_file_path)
    if [ "$sower_block" != "key not found" ]; then
        echo "Updating sowerConfig Block"
        yq eval-all 'select(fileIndex == 0) * {"sower": {"sowerConfig": select(fileIndex == 1).sower.sowerConfig}}' "$ci_default_manifest_values_yaml" "$new_manifest_values_file_path" -i
        # Update the SA names for sower jobs in SowerConfig section
        sed -i 's/^\([[:space:]]*\)serviceAccountName: .*/\1serviceAccountName: sower-service-account/' "$ci_default_manifest_values_yaml"
        # Update SA name in sower block
        yq eval ".sower.serviceAccount.name = \"sower-service-account\"" -i "$ci_default_manifest_values_yaml"
    fi

    ####################################################################################
    # Make sure the blocks of values.yaml in ci default are in reflection of the blocks
    # of values.yaml in new_manifest_values_file_path.
    ####################################################################################
    # Get all the top-level keys from both files
    keys_ci=$(yq eval 'keys' $ci_default_manifest_values_yaml -o=json | jq -r '.[]')
    keys_manifest=$(yq eval 'keys' $new_manifest_values_file_path -o=json | jq -r '.[]')

    # Remove blocks from $ci_default_manifest_values_yaml that are not present in new_manifest_values_file_path
    echo "###################################################################################"
    for key in $keys_ci; do
    if ! echo "$keys_manifest" | grep -q "^$key$"; then
        if [[ "$key" != "postgresql" && "$key" != "global" && "$key" != "external-secrets" ]]; then
            echo "Removing ${key} section in default ci manifest as its not present in target manifest"
            yq eval "del(.$key)" -i $ci_default_manifest_values_yaml
        fi
    fi
    done

    # Add blocks from new_manifest_values_file_path that are not present in $ci_default_manifest_values_yaml
    echo "###################################################################################"
    for key in $keys_manifest; do
    if ! echo "$keys_ci" | grep -q "^$key$"; then
      echo "Adding ${key} section in default ci manifest as its present in target manifest"
      yq eval ". |= . + {\"$key\": $(yq eval .$key $new_manifest_values_file_path -o=json)}" -i $ci_default_manifest_values_yaml
    fi
    done

    ####################################################################################
    # Update images for each service from $new_manifest_values_file_path
    ####################################################################################
    echo "###################################################################################"
    for key in $keys_manifest; do
    # TODO: remove gen3-embeddings once the gen3-embedding issue is resolved
    if [[ "$key" != "global" && "$key" != "ambassador" && "$key" != "gen3-embeddings" ]]; then
      service_enabled_value=$(yq eval ".${key}.enabled" $new_manifest_values_file_path)
      ci_enabled_value=$(yq eval ".${key}.enabled" $ci_default_manifest_values_yaml)
      gen3_helm_enabled_value=$(yq eval ".${key}.enabled" "$gen3_helm_values_file_path")
      image_tag_value=$(yq eval ".${key}.image.tag" $new_manifest_values_file_path 2>/dev/null)
      # Check if the service_enabled_value is false
      if [ "$(echo -n $service_enabled_value)" = "false" ]; then
          echo "Disabling ${key} service as enabled is set to ${service_enabled_value} in new manifest values"
          yq eval ".${key}.enabled = false" -i "$ci_default_manifest_values_yaml"
      elif [ "$service_enabled_value" = null ] && [ "$gen3_helm_enabled_value" = "false" ]; then
          echo "Disabling ${key} service as enabled is set to ${service_enabled_value} in new manifest values and ${gen3_helm_enabled_value} in gen3-helm"
          yq eval ".${key}.enabled = false" -i "$ci_default_manifest_values_yaml"
      elif [ "$image_tag_value" = "null" ]; then
          echo "Using CI default image value for ${key}"
      else
        if [[ "$ci_enabled_value" == "false" && "$service_enabled_value" == "true" ]]; then
          yq eval ".${key}.enabled = true" -i $ci_default_manifest_values_yaml
        fi
        echo "Updating ${key} service to tag ${image_tag_value}"
        if [ ! -z "$image_tag_value" ]; then
            yq eval ".${key}.image.tag = \"$image_tag_value\"" -i $ci_default_manifest_values_yaml
            repository=$(yq eval ".${key}.image.repository" $new_manifest_values_file_path 2>/dev/null)
            if [[ "$key" == "frontend-framework" ]]; then
              repository=$(yq eval ".frontend-framework.image.repository // \"key not found\"" "$new_manifest_values_file_path")
            fi
            if [ "$repository" != "null" ]; then
              echo "Updating ${key} service to repo ${repository}"
              yq eval ".${key}.image.repository = \"$repository\"" -i $ci_default_manifest_values_yaml
            fi
        fi
      fi
    else
      echo "Skipping image update for global section"
    fi
    done

    ############################################################################################################################
    # Perform operations for global and other sections under values.yaml
    ############################################################################################################################
    keys=("global.dictionaryUrl"
      "global.portalApp"
      "global.netPolicy.enabled"
      "global.netPolicy.dbSubnets"
      "global.environment"
      "global.frontendRoot"
      "ssjdispatcher.indexing"
      "metadata.useAggMds"
      # "metadata.aggMdsNamespace"
      # "metadata.aggMdsDefaultDataDictField"
    )
    echo "###################################################################################"
    for key in "${keys[@]}"; do
        ci_value=$(yq eval ".$key // \"key not found\"" $ci_default_manifest_values_yaml)
        manifest_value=$(yq eval ".$key // \"key not found\"" $new_manifest_values_file_path)
        if [ "$manifest_value" = "key not found" ]; then
            echo "The key '$key' is not present in target manifest: making sure it's unset in CI manifest..."
            if [[ "$ci_value" != "key not found" ]]; then
                echo "Removing key '$key' from CI env configuration"
                yq eval "del(.$key)" -i $ci_default_manifest_values_yaml
            fi
        else
            echo "CI default value of the key '$key' is: $ci_value"
            echo "Manifest value of the key '$key' is: $manifest_value: updating '$key' to that in CI manifest..."
            yq eval ".${key} = \"${manifest_value}\"" -i "$ci_default_manifest_values_yaml"
        fi
    done

    ############################################################################################################################
    # Set jupyterNamespace to empty for ambassador and hatchery if found
    ############################################################################################################################
    keys=("ambassador.jupyterNamespace"
    "hatchery.jupyterNamespace")
    echo "###################################################################################"
    for key in "${keys[@]}"; do
        ci_value=$(yq eval ".$key // \"key not found\"" $ci_default_manifest_values_yaml)
        if [ "$ci_value" = "key not found" ]; then
            echo "The key '$key' is not present in target manifest."
        else
            echo "CI default value of the key '$key' is: $ci_value"
            yq eval ".${key} = \"\"" -i "$ci_default_manifest_values_yaml"
        fi
    done

    # Update mds_url and common_url under metadata if present
    json_content=$(yq eval ".metadata.aggMdsConfig // \"key not found\"" "$ci_default_manifest_values_yaml")
    if [ -n "$json_content" ] && [ "$json_content" != "key not found" ]; then
        # Extract and update mds_url
        current_mds_url=$(echo "$json_content" | jq -r ".adapter_commons.gen3.mds_url // \"key not found\"")
        if [ "$current_mds_url" != "key not found" ]; then
            modified_json=$(echo "$json_content" | jq ".adapter_commons.gen3.mds_url = \"https://${namespace}.planx-pla.net/\"")
            yq eval --inplace ".metadata.aggMdsConfig = ${modified_json}" "$ci_default_manifest_values_yaml"
        fi

        # Extract and update commons_url
        current_commons_url=$(echo "$json_content" | jq -r ".adapter_commons.gen3.commons_url // \"key not found\"")
        if [ "$current_commons_url" != "key not found" ]; then
            modified_json=$(echo "$json_content" | jq ".adapter_commons.gen3.commons_url = \"${namespace}.planx-pla.net/\"")
            yq eval --inplace ".metadata.aggMdsConfig = ${modified_json}" "$ci_default_manifest_values_yaml"
        fi
    fi

    # Check if REGISTER_USERS_ON is set to true in manifest env. Delete from default ci manifest if set to false or not set
    register_users_on=$(yq eval '.fence.FENCE_CONFIG_PUBLIC.REGISTER_USERS_ON == true' "$new_manifest_values_file_path")
    if [[ "$register_users_on" != "true" ]]; then
      yq -i 'del(.fence.FENCE_CONFIG_PUBLIC.REGISTER_USERS_ON)' $ci_default_manifest_values_yaml
    fi

    # Check if google_enabled is set to true in manifest env. Delete from default ci manifest if set to false or not set
    google_enabled=$(yq eval '.global.manifestGlobalExtraValues.google_enabled == true' "$new_manifest_values_file_path")
    if [[ "$google_enabled" != "true" ]]; then
      yq -i 'del(.global.manifestGlobalExtraValues.google_enabled)' $ci_default_manifest_values_yaml
    fi

    # This is to make sure any changes for ci/default are run with portal for now
    if [[ $SOURCE_CONFIG == "ci/default" ]]; then
      echo "Current change is in ci/default, removing frontend-framework config"
      yq eval "del(.frontend-framework)" -i $ci_default_manifest_values_yaml
    fi

    # # To handle ohif-viewer APP_CONFIG for dicom-server and enable dicom-server
    # # TODO: Remove once dicom-server is removed from midrc prod
    ohif_appconfig_block=$(yq eval '.["ohif-viewer"].APP_CONFIG // "key not found"' "$new_manifest_values_file_path")
    if [[ "$ohif_appconfig_block" != "key not found" ]]; then
      yq eval-all '
        select(fileIndex == 0) as $dest |
        select(fileIndex == 1) as $src |
        $dest * {
          "ohif-viewer": ($dest.["ohif-viewer"] * {"APP_CONFIG": $src.["ohif-viewer"].APP_CONFIG})
        }
      ' $ci_default_manifest_values_yaml $new_manifest_values_file_path -i
    fi

    # Make sure the below blocks are removed from ci_default_manifest_values_yaml before deploying helm
    yq eval 'del(."mutatingWebhook", ."neuvector", ."dashboard", ."access-backend")' -i "$ci_default_manifest_values_yaml"

    # Remove auroraRdsCopyJob. Testing to see if this is blocking midrc prs
    yq eval 'del(."auroraRdsCopyJob")' -i $ci_default_manifest_values_yaml
fi

# Check whether specific services are enabled in the final manifest
audit_disabled=$(yq eval '.audit.enabled == false' $ci_default_manifest_values_yaml)
portal_disabled=$(yq eval '.portal.enabled == false' $ci_default_manifest_values_yaml)
ssjdispatcher_disabled=$(yq eval '.ssjdispatcher.enabled == false' $ci_default_manifest_values_yaml)

# Generate Google Prefix by using a random suffix so it is unqiue for each env.
random_suffix=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c6)
ENV_PREFIX="ci$random_suffix"
echo "ENV_PREFIX = $ENV_PREFIX"

# Create audit sqs queue and save to var.
AUDIT_QUEUE_NAME="ci-audit-service-sqs-${namespace}"
if [[ $audit_disabled != "true" ]]; then
  AUDIT_QUEUE_URL=$(aws sqs create-queue --queue-name "$AUDIT_QUEUE_NAME" --query 'QueueUrl' --output text)
  if [ -z "$AUDIT_QUEUE_URL" ]; then
    echo "Initial Audit SQS queue creation failed, retrying in 60 seconds..."
    sleep 60
    AUDIT_QUEUE_URL=$(aws sqs create-queue --queue-name "$AUDIT_QUEUE_NAME" --query 'QueueUrl' --output text)
    if [ -z "$AUDIT_QUEUE_URL" ]; then
      echo "SQS Audit queue creation failed after retry."
      exit 1
    fi
  fi
fi

# Create data upload sqs queue and save to var.
UPLOAD_QUEUE_NAME="ci-data-upload-bucket-${namespace}"
UPLOAD_SNS_ARN="arn:aws:sns:us-east-1:707767160287:ci-data-upload-bucket"
if [[ $ssjdispatcher_disabled != "true" ]]; then
  UPLOAD_QUEUE_URL=$(aws sqs create-queue --queue-name "$UPLOAD_QUEUE_NAME" --query 'QueueUrl' --output text)
  UPLOAD_QUEUE_ARN=$(aws sqs get-queue-attributes --queue-url "$UPLOAD_QUEUE_URL" --attribute-name QueueArn --query 'Attributes.QueueArn' --output text)
  if [ -z "$UPLOAD_QUEUE_URL" ]; then
    echo "Initial Upload SQS queue creation failed, retrying in 60 seconds..."
    sleep 60
    UPLOAD_QUEUE_URL=$(aws sqs create-queue --queue-name "$UPLOAD_QUEUE_NAME" --query 'QueueUrl' --output text)
    if [ -z "$UPLOAD_QUEUE_URL" ]; then
      echo "SQS Upload queue creation failed after retry."
      exit 1
    fi
  fi

  # Subscribing the SQS queue to the SNS topic.
  aws sns subscribe \
    --topic-arn "$UPLOAD_SNS_ARN" \
    --protocol sqs \
    --notification-endpoint "$UPLOAD_QUEUE_ARN"

  # Set SQS policy on SQS queue.
  cat <<EOF > raw-policy.json
{
  "Version": "2012-10-17",
  "Id": "sqspolicy",
  "Statement": [
    {
      "Sid": "100",
      "Effect": "Allow",
      "Principal": "*",
      "Action": "sqs:SendMessage",
      "Resource": "$UPLOAD_QUEUE_ARN",
      "Condition": {
        "ArnEquals": {
          "aws:SourceArn": "$UPLOAD_SNS_ARN"
        }
      }
    }
  ]
}
EOF

  # Step 2: Escape the policy JSON into a single string and embed it in the final file and save as final attributes JSON
  escaped_policy=$(jq -c . raw-policy.json | jq -R '{ Policy: . }')
  echo "$escaped_policy" > policy.json

  if ! aws sqs set-queue-attributes \
    --queue-url "$UPLOAD_QUEUE_URL" \
    --attributes file://policy.json ; then
    echo "❌ Failed to set SQS queue attributes" >&2
    exit 1
  fi
fi

HOSTNAME_WITHOUT_PORT=$HOSTNAME
if [[ "$HOSTNAME_WITHOUT_PORT" == *":"* ]]; then
  # Strip the port from the hostname to avoid `Invalid value: "localhost:8000"` errors in
  # some templates
  HOSTNAME_WITHOUT_PORT="${HOSTNAME_WITHOUT_PORT%%:*}"
fi
common_param_updates=(
  ".fence.FENCE_CONFIG_PUBLIC.GOOGLE_GROUP_PREFIX|$ENV_PREFIX"
  ".fence.FENCE_CONFIG_PUBLIC.MAX_BULK_DRS_REQUESTS|2"
  ".fence.FENCE_CONFIG_PUBLIC.GOOGLE_SERVICE_ACCOUNT_PREFIX|$ENV_PREFIX"
  ".indexd.defaultPrefix|$ENV_PREFIX/"
  ".indexd.secrets.userdb.fence|$EKS_CLUSTER_NAME"
  ".indexd.secrets.userdb.sheepdog|$EKS_CLUSTER_NAME"
  ".indexd.secrets.userdb.ssj|$EKS_CLUSTER_NAME"
  ".indexd.secrets.userdb.gateway|$EKS_CLUSTER_NAME"
  ".audit.server.sqs.url|$AUDIT_QUEUE_URL"
  ".ssjdispatcher.ssjcreds.sqsUrl|$UPLOAD_QUEUE_URL"
  ".fence.FENCE_CONFIG_PUBLIC.PUSH_AUDIT_LOGS_CONFIG.aws_sqs_config.sqs_url|$AUDIT_QUEUE_URL"
  ".ssjdispatcher.ssjcreds.jobPattern|s3://gen3-helm-data-upload-bucket/${ENV_PREFIX}/*"
  ".ssjdispatcher.ssjcreds.jobPassword|$EKS_CLUSTER_NAME"
  ".ssjdispatcher.ssjcreds.metadataservicePassword|$EKS_CLUSTER_NAME"
  ".revproxy.ingress.hosts[0].host|$HOSTNAME_WITHOUT_PORT"
  ".manifestservice.manifestserviceG3auto.hostname|$HOSTNAME"
  ".fence.FENCE_CONFIG_PUBLIC.BASE_URL|${HOSTNAME_PROTOCOL}://${HOSTNAME}/user"
  ".ssjdispatcher.gen3Namespace|${namespace}"
  ".funnel.externalSecrets.dbcreds|${namespace}-funnel-creds"
  ".funnel.externalSecrets.funnelOidcClient|${namespace}-funnel-oidc-client"
  ".funnel.Kubernetes.JobsNamespace|workflow-pods-${namespace}"
)

for item in "${common_param_updates[@]}"; do
  IFS='|' read -r property_path value <<< "$item"
  serviceblock=$(echo "$property_path" | awk -F'.' '{print $2}' | cut -d'[' -f1)
  if yq eval ".$serviceblock" "$ci_default_manifest_values_yaml" | grep -qv 'null'; then
    echo "Updating $property_path"
    yq eval "$property_path = \"$value\"" -i "$ci_default_manifest_values_yaml"
  else
    echo "Skipping update of $property_path as $serviceblock not found"
  fi
done

############################################################################################################################
# Enable JEG to be in its own namespace per pull request Ex: jupyter-pods-<namespace>
# This applies to test-env, service-env, manifest-env, and nightly environments.
############################################################################################################################
workspace_namespace="jupyter-pods-${namespace}"
#echo "###################################################################################"
echo "Configuring workspace/JEG namespace: ${workspace_namespace}"

# Configure JEG when present
jeg_enabled=$(yq eval '.jeg.enabled // false' "$ci_default_manifest_values_yaml")
if [ "$jeg_enabled" = "true" ]; then
    echo "JEG is enabled. Setting JEG workspace namespace to ${workspace_namespace}"
    yq eval ".jeg.workspaceNamespace = \"${workspace_namespace}\"" \
        -i "$ci_default_manifest_values_yaml"
    yq eval ".jeg.env.EG_NAMESPACE = \"${workspace_namespace}\"" \
        -i "$ci_default_manifest_values_yaml"
fi

# Configure workspace-proxy when present
workspace_proxy_enabled=$(yq eval '.["workspace-proxy"].enabled // false' "$ci_default_manifest_values_yaml")
if [ "$workspace_proxy_enabled" = "true" ]; then
    echo "workspace-proxy is enabled."
    yq eval ".\"workspace-proxy\".workspaceNamespace = \"${workspace_namespace}\"" \
        -i "$ci_default_manifest_values_yaml"
    yq eval ".\"workspace-proxy\".deploymentNamespace = \"${namespace}\"" \
        -i "$ci_default_manifest_values_yaml"
fi

####################################################################################
# Enable RAS passport/visa parsing features only for nightly-build-ff
####################################################################################
if [[ "$namespace" == nightly-build* ]]; then
  echo "Enabling visa parsing settings for nightly-builds"

  yq eval '.fence.FENCE_CONFIG_PUBLIC.GLOBAL_PARSE_VISAS_ON_LOGIN = true' -i "$ci_default_manifest_values_yaml"
  yq eval '.fence.FENCE_CONFIG_PUBLIC.ENABLE_VISA_UPDATE_CRON = true' -i "$ci_default_manifest_values_yaml"
fi

####################################################################################
# Trust the mock passport broker for RFC 8693 token exchange. prepare_ci_environment.py
# sets MOCK_PASSPORT_BROKER_ISSUER, and test_token_exchange.py deploys the broker
# (gen3_ci/helm_charts/mock-passport-broker) when it runs
####################################################################################
fence_block=$(yq eval ".fence // \"key not found\"" "$ci_default_manifest_values_yaml")
if [[ -n "$MOCK_PASSPORT_BROKER_ISSUER" && "$fence_block" != "key not found" ]]; then
  echo "Configuring fence to trust the mock passport broker '$MOCK_PASSPORT_BROKER_ISSUER' for token exchange"

  # The visas in exchanged passports are validated against GA4GH_VISA_ISSUER_ALLOWLIST. Keep fence's defaults if it is unset
  yq eval '.fence.FENCE_CONFIG_PUBLIC.GA4GH_VISA_ISSUER_ALLOWLIST = ((.fence.FENCE_CONFIG_PUBLIC.GA4GH_VISA_ISSUER_ALLOWLIST // ["{{BASE_URL}}", "https://sts.nih.gov", "https://stsstg.nih.gov"]) + [strenv(MOCK_PASSPORT_BROKER_ISSUER)] | unique)' -i "$ci_default_manifest_values_yaml"
  yq eval '.fence.FENCE_CONFIG_PUBLIC.TOKEN_EXCHANGE.enabled = true' -i "$ci_default_manifest_values_yaml"
  yq eval '.fence.FENCE_CONFIG_PUBLIC.TOKEN_EXCHANGE.allowed_subject_token_issuers[strenv(MOCK_PASSPORT_BROKER_ISSUER)] = {
    "allowed_subject_token_types": ["urn:ga4gh:params:oauth:token-type:passport", "urn:ietf:params:oauth:token-type:jwt"],
    "allowed_scopes": ["openid", "user", "data"],
    "max_token_lifetime": 3600
  }' -i "$ci_default_manifest_values_yaml"
fi

sed -i "s|FRAME_ANCESTORS: .*|FRAME_ANCESTORS: ${HOSTNAME_PROTOCOL}://${HOSTNAME}|" $ci_default_manifest_values_yaml

# Remove aws-es-proxy block
yq -i 'del(.aws-es-proxy)' $ci_default_manifest_values_yaml

# Check if sheepdog's fenceUrl key is present and update it
sheepdog_fence_url=$(yq eval ".sheepdog.fenceUrl // \"key not found\"" "$ci_default_manifest_values_yaml")
if [ "$sheepdog_fence_url" != "key not found" ]; then
    echo "Key sheepdog.fenceUrl found in \"$ci_default_manifest_values_yaml\""
    yq eval ".sheepdog.fenceUrl = \"${HOSTNAME_PROTOCOL}://$HOSTNAME/user\"" -i "$ci_default_manifest_values_yaml"
fi

# Check if global manifestGlobalExtraValues fenceUrl key is present and update it.
manifest_global_extra_values_fence_url=$(yq eval ".global.fenceURL // \"key not found\"" "$ci_default_manifest_values_yaml")
if [ "$manifest_global_extra_values_fence_url" != "key not found" ]; then
    echo "Key global.fenceURL found in \"$ci_default_manifest_values_yaml\""
    yq eval ".global.fenceURL = \"${HOSTNAME_PROTOCOL}://$HOSTNAME/user\"" -i "$ci_default_manifest_values_yaml"
fi

# delete the ssjdispatcher deployment so a new one will get created and use the new configuration file.
kubectl delete deployment -l app=ssjdispatcher -n ${namespace}

# Set env variable for ETL enabled or not
ETL_ENABLED=$(yq '.etl.enabled // "false"' "$ci_default_manifest_values_yaml")
echo "ETL_ENABLED=$ETL_ENABLED" >> "$GITHUB_ENV"

# Move portal block out of values.yaml into portal.yaml
touch $ci_default_manifest_portal_yaml
if [[ $portal_disabled != "true" ]]; then
  yq eval-all 'select(fileIndex == 0) * {"portal": select(fileIndex == 1).portal}' $ci_default_manifest_portal_yaml $ci_default_manifest_values_yaml -i
  yq eval 'del(.portal)' $ci_default_manifest_values_yaml -i
fi

# TODO: Delete this after nightly-build teardown is working properly with helm-ci-cleanup
if [[ "$namespace" == nightly-build* ]]; then
  echo "Deleting indexd-userdb for nightly-build"
  kubectl delete job indexd-userdb -n $namespace
fi

# For test-env-pr and  service-env-setup we set CI_ENV flag to gen3ff for frontend-framework
# For manifest-env-setup where target manifest is also ci/default, we will use portal and switch in future
# so env doesnt need portal configuration
if [[ "$setup_type" == "test-env-setup" || "$setup_type" == "service-env-setup" || ("$setup_type" == "manifest-env-setup"  && "$SOURCE_CONFIG" == "ci/default") ]]; then
  if [[ "$CI_ENV" == "gen3ff" ]]; then
    echo "Disabling portal service"
    yq eval ".portal.enabled = false" -i "$ci_default_manifest_portal_yaml"
    yq eval '.global.frontendRoot = "gen3ff"' --inplace "$ci_default_manifest_values_yaml"
  else
    echo "Deleting frontend service"
    yq eval 'del(.frontend-framework)' --inplace "$ci_default_manifest_values_yaml"
  fi
fi

# Allow workspace nginx routes and workspace-proxy service only for frontend-framework and
# if jeg and workspace-proxy is enabled.
frontend_enabled=$(yq eval '.frontend-framework.enabled // false' "$ci_default_manifest_values_yaml")
jeg_enabled=$(yq eval '.jeg.enabled // false' "$ci_default_manifest_values_yaml")
workspace_proxy_enabled=$(yq eval '.["workspace-proxy"].enabled // false' "$ci_default_manifest_values_yaml")
if [[ "$frontend_enabled" == "true" && "$jeg_enabled" == "true" && "$workspace_proxy_enabled" == "true" ]]; then
    echo "Keeping revproxy additionalConfigs, jeg and workspace-proxy for $SOURCE_CONFIG"
    # Disable ambassador to avoid workspace-proxy-service conflict
    echo "workspace-proxy enabled; disabling ambassador"
    yq eval '.ambassador.enabled = false' \
      -i "$ci_default_manifest_values_yaml"
else
    echo "Removing revproxy additionalConfigs and disabling workspace-proxy and jeg"
    yq eval 'del(.revproxy.additionalConfigs)' \
      -i "$ci_default_manifest_values_yaml"
    yq eval '.["workspace-proxy"].enabled = false' \
      -i "$ci_default_manifest_values_yaml"
    yq eval '.jeg.enabled = false' \
      -i "$ci_default_manifest_values_yaml"
fi

# Update job container images using flags in global section
# .global.fence_container_image
# .global.awshelper_container_image
yq eval '.global.fence_container_image = (.fence.image.repository + ":" + .fence.image.tag)' -i "$ci_default_manifest_values_yaml"
awshelper_block=$(yq eval ".awshelper // \"key not found\"" $ci_default_manifest_values_yaml)
if [ "$awshelper_block" != "key not found" ]; then
  yq eval '.global.awshelper_container_image = (.awshelper.image.repository + ":" + .awshelper.image.tag)' -i "$ci_default_manifest_values_yaml"
fi

# TODO: https://ctds-planx.atlassian.net/browse/GPE-2406
# Disable embedding-management-service if defined in values
if yq -e '.["embedding-management-service"]' "$ci_default_manifest_values_yaml" >/dev/null; then
  yq eval '.["embedding-management-service"].enabled = false' -i "$ci_default_manifest_values_yaml"
fi

install_helm_chart() {
  [[ "$REPO_FN" == "calypr/helm-charts" || "$REPO_FN" == "uc-cdis/ohsu-funnel-helm-charts" ]]
  install_funnel_chart_branch=$?

  # For custom helm branch
  if [[ "$helm_branch" != "master" || $install_funnel_chart_branch -eq 0 ]]; then
    git clone --branch "$helm_branch" https://github.com/uc-cdis/gen3-helm.git

    if [[ $install_funnel_chart_branch -eq 0 ]]; then
      echo "manually installing funnel helm chart (branch: $BRANCH)"

      # clone the modified OHSU Funnel chart repo, and call it version 999.0.0
      git clone --branch "$BRANCH" https://github.com/$REPO_FN.git gen3-helm/helm/ohsu-funnel-chart
      yq eval -i '.version = "999.0.0"' gen3-helm/helm/ohsu-funnel-chart/charts/funnel/Chart.yaml
      helm dependency update gen3-helm/helm/ohsu-funnel-chart/charts/funnel

      # update the Gen3 Funnel chart to point to the above (path to directory + matching version),
      # and call it version 999.0.0
      yq eval -i '(.dependencies[] | select(.name == "funnel") | .repository) = "file://../ohsu-funnel-chart/charts/funnel"' gen3-helm/helm/funnel/Chart.yaml
      yq eval -i '(.dependencies[] | select(.name == "funnel") | .version) = "999.0.0"' gen3-helm/helm/funnel/Chart.yaml
      yq eval -i '.version = "999.0.0"' gen3-helm/helm/funnel/Chart.yaml
      helm dependency update gen3-helm/helm/funnel

      # update the Gen3 chart to point to the above, and call it version 999.0.0
      yq eval -i '(.dependencies[] | select(.name == "funnel") | .version) = "999.0.0"' gen3-helm/helm/gen3/Chart.yaml
      yq eval -i '.version = "999.0.0"' gen3-helm/helm/gen3/Chart.yaml
    fi

    helm dependency update gen3-helm/helm/gen3
    cat $ci_default_manifest_values_yaml | grep -i "elasticsearch:"

    echo "installing helm chart"
    if helm upgrade --install ${namespace} gen3-helm/helm/gen3 --set global.hostname="${HOSTNAME_WITHOUT_PORT}" -f $ci_default_manifest_values_yaml -f $ci_default_manifest_portal_yaml -n "${namespace}" --debug; then
      echo "Helm chart installed!"
    else
      return 1
    fi
  else
    helm repo add gen3 https://helm.gen3.org
    helm repo update
    if helm upgrade --install ${namespace} gen3/gen3 --set global.hostname="${HOSTNAME_WITHOUT_PORT}" -f $ci_default_manifest_values_yaml -f $ci_default_manifest_portal_yaml -n "${namespace}" --debug; then
      echo "Helm chart installed!"
    else
      return 1
    fi
  fi
  return 0
}

ci_es_indices_setup() {
  echo "Setting up ES port-forward..."
  label="app=gen3-elasticsearch-master"
  max_retries=3
  delay=30

  for attempt in $(seq 1 $max_retries); do
    echo "Attempt $attempt..."
    if kubectl get pod -l "$label" -n ${namespace}| grep -q 'gen3-elasticsearch-master'; then
      if kubectl wait --for=condition=ready pod -l "$label" --timeout=5m -n ${namespace}; then
        echo "Pod is ready!"
        break
      fi
    else
      echo "Elasticsearch Pod not found."
    fi

    if [ "$attempt" -lt "$max_retries" ]; then
      echo "Retrying in $delay seconds..."
      sleep "$delay"
    else
      echo "Failed after $max_retries attempts."
      exit 1
    fi
  done

  echo "Running ci_setup.sh with timeout..."
  chmod 755 test_data/test_setup/ci_es_setup/ci_setup.sh
  touch output.txt
  bash test_data/test_setup/ci_es_setup/ci_setup.sh ${namespace} &> output.txt
  # cat output.txt
  kubectl delete pods -l app=guppy -n ${namespace}

  echo "Killing port-forward process..."
}

wait_for_pods_ready() {
  export timeout=1800  # 30 min
  export interval=20

  end=$((SECONDS + timeout))
  failedPodsTimneout=$((SECONDS + 300))  # 5 min
  while [ $SECONDS -lt $end ]; do
    echo '[wait_for_pods_ready] Pods:'
    kubectl get pods -n ${namespace}

    # Get JSON for not-ready, non-terminating pods
    not_ready_json=$(kubectl get pods -l app!=gen3job -n "${namespace}" -o json | \
      jq '[.items[]
        | select(
            (.metadata.deletionTimestamp == null) and
            ((.status.phase != "Running") or
            (.status.containerStatuses[]?.ready != true))
        )
      ]')

    not_ready_count=$(echo "$not_ready_json" | jq 'length')

    if [ "$not_ready_count" -eq 0 ]; then
      n_pods=$(kubectl get pods -l app!=gen3job -n "${namespace}" -o json | jq '[.items[]]' | jq 'length')
      if [ "$n_pods" -eq 0 ]; then
        echo "❌ No running pods!"
        return 1
      fi
      echo "✅ All pods containers are Ready"
      return 0
    fi

    echo "⏳ Waiting... ($not_ready_count pods have containers not ready)"
    sleep $interval

    failure_pods=$(kubectl get pods -l app!=gen3job -n "${namespace}" -o json | jq -r '
      .items[]
      | select(
          any(.status.containerStatuses[]?;
            .state.waiting.reason == "ImagePullBackOff"
            or .state.waiting.reason == "ErrImagePull"
            or .state.waiting.reason == "CrashLoopBackOff"
          )
        )
      | .metadata.name')
    # give failed pods a chance to recover (e.g. some apps fail until other apps are running),
    # but give up early if they don't recover in time
    if [[ $SECONDS -gt $failedPodsTimneout && -n "$failure_pods" ]]; then
      echo "❌ Giving up! Failed pods: $failure_pods"
      # add multiline list of failed pods to GITHUB_ENV so they can be commented on the PR
      echo "FAILURE_PODS<<EOF" >> $GITHUB_ENV
      echo $failure_pods >> $GITHUB_ENV
      echo "EOF" >> $GITHUB_ENV

      echo "[wait_for_pods_ready] Describing failed pods:"
      echo "$failure_pods" | while IFS= read -r pod; do
        echo "======= Describing $pod:"
        kubectl describe pod $pod -n "${namespace}"
        echo "======= Logs for $pod:"
        kubectl logs $pod -n "${namespace}" --all-containers --tail -1
      done
      return 1
    fi
  done

  echo "❌ Timeout: Pods' containers not ready"

  echo "[wait_for_pods_ready] Describing pods that are not ready:"
  echo "$not_ready_json" | jq -r '.[] | .metadata.name as $pod_name | $pod_name' | while IFS= read -r pod; do
    echo "======= Describing $pod:"
    kubectl describe pod $pod -n "${namespace}"
    echo "======= Logs for $pod:"
    kubectl logs $pod -n "${namespace}" --all-containers --tail -1
  done

  echo "$not_ready_json" | jq -r '.[] |
    .metadata.name as $pod_name |
    .status.containerStatuses[]?
    | select(.ready != true)
    | "🔴 Pod: \($pod_name), Container: \(.name) is NOT ready"'

  kubectl get pods -n "${namespace}"
  return 1
}

# 🚀 Run the helm install and then wait for pods if successful
if install_helm_chart; then
  if kubectl get deployment guppy-deployment -n "${namespace}" >/dev/null 2>&1; then
    echo "Guppy is running in this env, setting up ES indices"
    ci_es_indices_setup
    kubectl rollout restart deployment guppy-deployment -n "${namespace}"
  else
    echo "Guppy is not running in this env, skipping ES index setup"
  fi
  wait_for_pods_ready
  if [[ $? -ne 0 ]]; then
    echo "❌ wait_for_pods_ready failed"
    exit 1
  fi

  # Configure frontend-framework Jupyter assets only for nightly-build-ff
  jeg_enabled=$(yq eval '.jeg.enabled // false' "$ci_default_manifest_values_yaml")
  if [[ "$CI_ENV" == "gen3ff" && "$jeg_enabled" == "true" ]]; then
    echo "Configuring frontend-framework jupyter_assets_path for FEF for config/ci workdir"
    kubectl set env deployment/frontend-framework-deployment \
      -n "${namespace}" \
      JUPYTER_ASSETS_ROOT_PATH=/ci/jupyter-workspaces/assets
  fi
else
  echo "❌ Helm chart installation failed"
  exit 1
fi

# Run usersync only when Fence is enabled
if kubectl get deployment fence-deployment -n "${namespace}" >/dev/null 2>&1; then
  echo "Fence is enabled. Running usersync..."
  jobName="usersync-manual"
  kubectl delete job "$jobName" -n "${namespace}" --ignore-not-found

  if ! kubectl create job --from=cronjob/usersync "$jobName" -n "${namespace}"; then
    echo "Failed to create usersync job"
    exit 1
  fi
  if kubectl wait --for=condition=complete "job/$jobName" --namespace="${namespace}" --timeout=10m; then
    echo "usersync completed successfully"
  else
    echo "usersync did not complete successfully:"
    echo "======= Describing $jobName:"
    kubectl describe pod -l job-name="$jobName" -n "${namespace}"
    echo "======= Logs for $jobName:"
    kubectl logs -l job-name="$jobName" -n "${namespace}" --all-containers --tail=-1
    exit 1
  fi
else
  echo "Fence is not deployed. Skipping usersync."
fi

echo "YAY!!! Env is up..."
exit 0
