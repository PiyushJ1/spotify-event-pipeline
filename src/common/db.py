from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from dotenv import load_dotenv
import os

load_dotenv(override=True)

DATABASE_URL = str(os.getenv("DATABASE_URL"))

# Neon drops idle connections (and suspends compute), so a long-running API process
# would otherwise reuse a dead pooled connection: "SSL connection has been closed unexpectedly".
engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# try:
#     Base.metadata.create_all(bind=engine)
# except:
#     print("Failed to create db tables")
