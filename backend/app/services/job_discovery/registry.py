from app.services.job_discovery.aggregators import JobicyAdapter, RemoteOkAdapter, RemotiveAdapter
from app.services.job_discovery.ashby import AshbyAdapter
from app.services.job_discovery.careers import AmazonAdapter, AtlassianAdapter, OracleHcmAdapter
from app.services.job_discovery.mail_intake import JobMailAdapter
from app.services.job_discovery.search_apis import AdzunaAdapter, CareerjetAdapter, JoobleAdapter, JSearchAdapter
from app.services.job_discovery.greenhouse import GreenhouseAdapter
from app.services.job_discovery.lever import LeverAdapter
from app.services.job_discovery.workday import WorkdayAdapter
from app.services.job_discovery.smartrecruiters import SmartRecruitersAdapter

ADAPTERS = {a.name: a for a in (GreenhouseAdapter(), LeverAdapter(), AshbyAdapter(), SmartRecruitersAdapter(), AmazonAdapter(), AtlassianAdapter(), OracleHcmAdapter(), WorkdayAdapter(), RemotiveAdapter(), RemoteOkAdapter(), JobicyAdapter(),
                                           JobMailAdapter(), AdzunaAdapter(), JoobleAdapter(), CareerjetAdapter(), JSearchAdapter())}
