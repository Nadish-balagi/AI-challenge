import json

# Paste the complete model answer, including its [ and ], inside this string.
response = r'''
[{"customer_name":"Pioneer Process","order_id":"MS-10464","product":"MS-TOO-0279","quantity":3,"order_date":null},{"customer_name":"Pioneer Process","order_id":"MS-10464","product":"MS-VAL-0210","quantity":2,"order_date":null}]
'''

data = json.loads(response)

print("Valid JSON")
print("Total order lines:", len(data))
