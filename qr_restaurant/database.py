import mysql.connector

def get_db_connection():
    return mysql.connector.connect(
        host="localhost",
        user="root",          # Kendi MySQL kullanıcı adın
        password="",          # Kendi MySQL şifren
        database="qr_restaurant"
    )