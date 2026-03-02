#!/usr/bin/env python3
"""
Initialize the transcription database.

Usage:
    python init-db.py [--drop]
    
Options:
    --drop    Drop existing tables before creating (DANGEROUS!)
"""

import argparse
import sys
from pathlib import Path

# Add parent directory to path for shared module
sys.path.insert(0, str(Path(__file__).parent.parent))

from shared.db import check_connection, init_db


def main():
    parser = argparse.ArgumentParser(description="Initialize the transcription database")
    parser.add_argument(
        "--drop",
        action="store_true",
        help="Drop existing tables before creating (DANGEROUS!)",
    )
    args = parser.parse_args()
    
    print("Checking database connection...")
    if not check_connection():
        print("ERROR: Cannot connect to database")
        print("Make sure PostgreSQL is running and credentials are configured.")
        print("\nEnvironment variables:")
        print("  DATABASE_URL - Full connection URL, OR:")
        print("  POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER, POSTGRES_PASSWORD")
        print("\nOr create ~/.config/grid/credentials.env with TRANSCRIPTION_DB_PASSWORD=...")
        sys.exit(1)
    
    print("Connected to database successfully!")
    
    if args.drop:
        print("\nWARNING: This will drop all existing tables and data!")
        confirm = input("Type 'yes' to confirm: ")
        if confirm.lower() != "yes":
            print("Aborted.")
            sys.exit(1)
    
    print("\nInitializing database schema...")
    init_db(drop_existing=args.drop)
    
    print("\nDatabase initialized successfully!")
    print("\nTables created:")
    print("  - jobs       (transcription job queue)")
    print("  - workers    (worker registration)")
    print("  - settings   (configuration store)")
    print("\nViews created:")
    print("  - queue_stats")
    print("  - recent_jobs")
    print("  - worker_stats")


if __name__ == "__main__":
    main()
