#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
cat > customers.csv <<'E'
id,name,email,balance
1,Ada Berg,ada@example.com,10
2,Bo Lund,bo@example.com,0
2,Bo Lund,bo@example.com,0
3,Cy Dahl,cy@example.com,25
4,Ada Berg,ada.berg@example.org,310
5,Di Falk,di@example.com,5
E
