import sqlite3

def create_database():
    conn = sqlite3.connect('printer_data.db')
    c = conn.cursor()

    # Create a table to store printer information
    c.execute('''
    CREATE TABLE IF NOT EXISTS printers (
        id INTEGER PRIMARY KEY,
        printer_name TEXT NOT NULL,
        ip_address TEXT NOT NULL,
        model TEXT NOT NULL,
        serial_number TEXT NOT NULL
    )
    ''')
    
    conn.commit()
    conn.close()


def insert_printer(printer_name, ip_address, model, serial_number):
    conn = sqlite3.connect('printer_data.db')
    c = conn.cursor()

    # Insert printer data into the database
    c.execute('''
    INSERT INTO printers (printer_name, ip_address, model, serial_number)
    VALUES (?, ?, ?, ?)
    ''', (printer_name, ip_address, model, serial_number))
    
    conn.commit()
    conn.close()



def create_new_table(table_name):

    if not table_name.isidentifier():
        raise ValueError("Invalid table name")
    
    conn = sqlite3.connect('printer_data.db')
    cursor= conn.cursor()

    # Create a table to store printer information
    query = f'''
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            password TEXT NOT NULL
        )
    '''
    
    cursor.execute(query)
    conn.commit()
    conn.close()


def fetch_data_from_table(table_name):
    conn = sqlite3.connect('printer_data.db')
    c = conn.cursor()

    # Fetch all printers from the database
    query = f'SELECT * FROM {table_name}'
    c.execute(query)
    printers = c.fetchall()
    conn.close()
    
    return printers


def insert_user(username, password):
    conn = sqlite3.connect('printer_data.db')
    c = conn.cursor()

    # Insert printer data into the database
    c.execute('''
    INSERT INTO user_model (username, password)
    VALUES (?,?)
    ''', (username, password))
    
    conn.commit()
    conn.close()



# Example Usage
# create_database()
# insert_printer("Printer1", "192.168.1.100", "ModelX", "SN12345")
# create_new_table("user_model")
# printers = fetch_printers()
# print("printers",printers)
# printers = fetch_data_from_table('printers')
# users = insert_user("hai", "1233")
# users = fetch_data_from_table('user_model')
insert_printer("epson", "192.10.20.30", "hh", "12345")
users = fetch_data_from_table('printers')
print("users",users)