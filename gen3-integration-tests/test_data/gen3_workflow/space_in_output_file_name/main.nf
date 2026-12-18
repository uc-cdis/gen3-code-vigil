// Workflow from TES issue #85 (space in output file name)
process write_file_with_space_in_name {
    container 'quay.io/biocontainers/ubuntu:24.04'

    publishDir 'results', mode: 'move'

    output:
    path "name with space.txt"

    script:
    """
    echo "Hello with space" > "name with space.txt"
    """
}

workflow {
    write_file_with_space_in_name()
}
