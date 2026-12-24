import os
import sys
import oci

def set_output(name, value):
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")

def main():
    tenancy_id = os.environ["OCI_TENANCY_OCID"].strip()
    subnet_id = os.environ["OCI_SUBNET_OCID"].strip()
    ssh_public_key = os.environ["SSH_PUBLIC_KEY"].strip()

    config = {
        "user": os.environ["OCI_USER_OCID"].strip(),
        "key_file": "/tmp/oci_api_key.pem",
        "fingerprint": os.environ["OCI_FINGERPRINT"].strip(),
        "tenancy": tenancy_id,
        "region": "ap-mumbai-1",
    }
    oci.config.validate_config(config)

    identity = oci.identity.IdentityClient(config)
    compute = oci.core.ComputeClient(config)

    existing = compute.list_instances(
        compartment_id=tenancy_id,
        display_name="tradesim-app",
    ).data
    active = [i for i in existing if i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    if active:
        print(f"Instance tradesim-app already exists: {active[0].id} ({active[0].lifecycle_state})")
        set_output("claimed", "true")
        sys.exit(0)

    ads = identity.list_availability_domains(tenancy_id).data
    ad_name = ads[0].name

    images = compute.list_images(
        compartment_id=tenancy_id,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        shape="VM.Standard.A1.Flex",
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    standard_images = [img for img in images if "Minimal" not in img.display_name]
    if not standard_images:
        print("No Canonical Ubuntu 24.04 ARM image found.")
        sys.exit(1)
    image_id = standard_images[0].id

    launch_details = oci.core.models.LaunchInstanceDetails(
        availability_domain=ad_name,
        compartment_id=tenancy_id,
        display_name="tradesim-app",
        shape="VM.Standard.A1.Flex",
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=1.0,
            memory_in_gbs=6.0,
        ),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id,
            assign_public_ip=True,
            display_name="tradesim-app-vnic",
        ),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            source_type="image",
            image_id=image_id,
        ),
        metadata={"ssh_authorized_keys": ssh_public_key},
    )

    try:
        response = compute.launch_instance(launch_details)
        print(f"SUCCESS: Claimed tradesim-app! Instance OCID: {response.data.id}")
        set_output("claimed", "true")
    except oci.exceptions.ServiceError as e:
        msg = e.message or ""
        if e.status == 500 and "Out of host capacity" in msg:
            print(f"Out of host capacity in {ad_name}. Will retry on next schedule.")
            set_output("claimed", "false")
            sys.exit(0)
        if e.status == 429:
            print("Rate limited by OCI. Will retry on next schedule.")
            set_output("claimed", "false")
            sys.exit(0)
        print(f"OCI API Error ({e.status} - {e.code}): {msg}")
        sys.exit(1)

if __name__ == "__main__":
    main()
