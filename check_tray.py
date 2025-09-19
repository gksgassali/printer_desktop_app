# find_page_count.py
#
# A Python script to walk the entire SNMP tree of a printer
# and search for a specific page count value.

import asyncio
from pysnmp.hlapi.asyncio import *
from pysnmp.smi import builder, view, error

async def find_page_count(ip: str, community: str, target_value: int) -> None:
    """
    Performs a full SNMP walk and searches for a specific Counter32 value.

    Args:
        ip (str): The printer's IP address.
        community (str): The SNMP community string.
        target_value (int): The page count value to search for.
    """
    # Create the SNMP engine and transport target.
    snmp_engine = SnmpEngine()
    community_data = CommunityData(community, mpModel=0)
    transport_target = await UdpTransportTarget.create((ip, 161))
    
    # We will perform a walk starting from a very general OID (the root of the private MIB)
    # to find any counter that matches our target value.
    start_oid = ObjectType(ObjectIdentity("1.3.6"))
    
    print(f"Searching for SNMP counter with value: {target_value}...")
    
    try:
        while True:
            # The next_cmd performs a single SNMP GETNEXT request.
            # Timeout and retries are passed to this function.
            error_indication, error_status, error_index, var_binds = await next_cmd(
                snmp_engine,
                community_data,
                transport_target,
                ContextData(),
                start_oid,
                lookupMib=False, # Set to False to prevent MIB lookups and speed up the walk
                timeout=5,
                retries=2
            )

            if error_indication:
                print(f"SNMP Error: {error_indication}")
                break
            
            if error_status:
                print(f"SNMP Error: {error_status.prettyPrint()} at {error_index}")
                break

            for oid, value in var_binds:
                if value is None: # End of MIB view
                    return
                    
                # We are only interested in counter types that match our value.
                if isinstance(value, (Counter32, Counter64)):
                    current_value = int(value)
                    if current_value == target_value:
                        print(f"Found a match!")
                        print(f"  OID: {oid.prettyPrint()}")
                        print(f"  Value: {current_value}")
                        return  # Found it, so we can exit.
                
                # Update the starting OID for the next iteration
                start_oid = ObjectType(ObjectIdentity(oid))

    except Exception as e:
        print(f"An unexpected error occurred: {e}")
    
    print("\nSearch complete. No matching OID found.")

def main():
    """
    Main function to run the page count search.
    """
    # Replace with your printer's IP and community string
    PRINTER_IP = "192.168.4.16"
    SNMP_COMMUNITY = "public"
    TARGET_COUNT = 52656 # The total page count from your admin panel

    # Run the async function
    asyncio.run(find_page_count(PRINTER_IP, SNMP_COMMUNITY, TARGET_COUNT))

if __name__ == "__main__":
    main()
