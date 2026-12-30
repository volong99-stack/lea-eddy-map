
from explore import *
# OCD public pool names from the original December 19 source.
def pooltable():
 with open(os.path.join(B,'update-data','onrr-refresh','ocd-pool-names.json'),encoding='utf-8') as f:return json.load(f)
