import argparse
import re
import shlex
import subprocess

PROVIDER_ID = 'github-main-prod'


def setup(args):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', args.repository):
        raise ValueError('invalid_github_repository')
    if not re.fullmatch(r'[a-z][a-z0-9-]+', args.project) or not args.project_number.isdigit():
        raise ValueError('invalid_gcp_project')
    prefix = ['gcloud', '--project', args.project]
    deployer = 'ibb-goals-deployer@' + args.project + '.iam.gserviceaccount.com'
    pool = 'projects/' + args.project_number + '/locations/global/workloadIdentityPools/ibb-github'
    provider = pool + '/providers/' + PROVIDER_ID
    mapping = 'google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref'
    condition = ("assertion.repository == '" + args.repository + "' && assertion.ref == 'refs/heads/main'"
        " && assertion.workflow_ref == '" + args.repository + "/.github/workflows/cloud-run.yml@refs/heads/main'")
    def run(parts, *, allow_exists=False):
        cmd = prefix + parts
        print(shlex.join(cmd), flush=True)
        if not args.apply:
            return False
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode:
            if allow_exists and 'ALREADY_EXISTS' in result.stderr:
                return True
            raise RuntimeError(result.stderr.strip() or 'cloud_setup_failed')
        return False
    if args.apply:
        observed = subprocess.check_output(prefix + ['projects','describe',args.project,'--format=value(projectNumber)'], text=True).strip()
        if observed != args.project_number:
            raise ValueError('project_number_does_not_match')
    run(['services','enable','sts.googleapis.com','iamcredentials.googleapis.com'])
    run(['iam','service-accounts','create','ibb-goals-deployer','--display-name=IBB GitHub Deployer'], allow_exists=True)
    run(['iam','workload-identity-pools','create','ibb-github','--location=global','--display-name=IBB GitHub Actions'], allow_exists=True)
    flags = ['--location=global','--workload-identity-pool=ibb-github','--display-name=GitHub main production','--issuer-uri=https://token.actions.githubusercontent.com',
        '--attribute-mapping=' + mapping,'--attribute-condition=' + condition]
    exists = run(['iam','workload-identity-pools','providers','create-oidc',PROVIDER_ID,*flags], allow_exists=True)
    if exists:
        run(['iam','workload-identity-pools','providers','update-oidc',PROVIDER_ID,*flags])
    run(['iam','service-accounts','add-iam-policy-binding',deployer,
        '--member=principalSet://iam.googleapis.com/' + pool + '/attribute.repository/' + args.repository,
        '--role=roles/iam.workloadIdentityUser','--condition=None','--format=none'])
    for role in ('roles/run.admin','roles/cloudscheduler.admin','roles/serviceusage.serviceUsageConsumer'):
        run(['projects','add-iam-policy-binding',args.project,'--member=serviceAccount:' + deployer,
            '--role=' + role,'--condition=None','--format=none'])
    run(['artifacts','repositories','add-iam-policy-binding','inspectbeforebuy','--location=us-east1',
        '--member=serviceAccount:' + deployer,'--role=roles/artifactregistry.writer','--condition=None','--format=none'])
    for identity in ('runtime','ui','tasks'):
        account = 'ibb-goals-' + identity + '@' + args.project + '.iam.gserviceaccount.com'
        roles = ['roles/iam.serviceAccountUser']
        if identity in ('ui','tasks'):
            roles.append('roles/iam.serviceAccountTokenCreator')
        for role in roles:
            run(['iam','service-accounts','add-iam-policy-binding',account,'--member=serviceAccount:' + deployer,
                '--role=' + role,'--condition=None','--format=none'])
    print('\nGitHub Actions repository variable: GCP_WIF_PROVIDER=' + provider)
    print('After reviewing the workflow and setup: IBB_DEPLOY_ENABLED=true')
    return provider


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', default='ac215-507917')
    parser.add_argument('--project-number', default='721196866177')
    parser.add_argument('--repository', default='jackwu-beep/AC215_OtherCandidate')
    parser.add_argument('--apply', action='store_true')
    setup(parser.parse_args())
