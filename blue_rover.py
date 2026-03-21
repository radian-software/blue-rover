#!/usr/bin/env python3

from typing import Any
import dotenv

dotenv.load_dotenv()

import argparse
from dataclasses import dataclass
from datetime import date, datetime
import functools
import json
import os
from pathlib import Path
import re
import sys
import traceback

import gql
import gql.transport.requests

this_dir = Path(__file__).parent.resolve()


@functools.cache
def get_query(name: str) -> gql.GraphQLRequest:
    with open(this_dir / "queries" / f"{name}.graphql") as f:
        return gql.gql(f.read())


@dataclass
class FullName:
    first: str
    last: str

    @staticmethod
    def from_graphql(data) -> FullName:
        return FullName(
            first=data["firstName"],
            last=data["lastName"],
        )


@dataclass
class DateRange:
    start: date
    end: date

    @staticmethod
    def from_graphql(data) -> DateRange:
        fmt = "%Y-%m-%d"
        return DateRange(
            start=date.strptime(data["subStartDate"], fmt),
            end=date.strptime(data["subEndDate"], fmt),
        )


@dataclass
class TimeRange:
    start: datetime
    end: datetime

    @staticmethod
    def from_graphql(data) -> TimeRange:
        fmt = "%Y-%m-%dT%H:%M:%S"
        return TimeRange(
            start=datetime.strptime(data["subStartTimeLocal"], fmt),
            end=datetime.strptime(data["subEndTimeLocal"], fmt),
        )


@dataclass
class StreetAddress:
    street: str
    city: str
    postal_code: str

    @staticmethod
    def from_graphql(data) -> StreetAddress:
        return StreetAddress(
            street=data["address1"],
            city=data["city"],
            postal_code=data["postalCode"],
        )


@dataclass
class School:
    district_name: str
    name: str
    street_address: StreetAddress
    phone_number: str

    @staticmethod
    def from_graphql(data) -> School:
        return School(
            district_name=data["organizationName"],
            name=data["location"]["name"],
            street_address=StreetAddress.from_graphql(data["location"]),
            phone_number=data["location"]["phoneNumber"],
        )


@dataclass
class Assignment:
    school: School
    absent_teacher_name: FullName
    job_name: str
    pay_description: str
    date_range: DateRange
    time_range: TimeRange

    @staticmethod
    def from_graphql(data) -> Assignment:
        (school,) = data["needSubDetails"]
        return Assignment(
            school=School.from_graphql(school),
            absent_teacher_name=FullName.from_graphql(data["absence"]["employee"]),
            job_name=data["position"]["title"],
            pay_description=data["payInfoSummary"]["summaryLabel"],
            date_range=DateRange.from_graphql(data),
            time_range=TimeRange.from_graphql(data),
        )


@dataclass
class Error:
    event: str
    traceback: str
    params: dict

    @staticmethod
    def from_exception(event: str, **params) -> Error:
        return Error(
            event=event,
            traceback=traceback.format_exc(),
            params=params,
        )


class BlueRover:

    def __init__(self, auth_token: str, *, debug_mock_response: dict | None = None):
        if len(re.findall(r"\.", auth_token)) != 2:
            raise Exception(
                "Bad REDROVER_AUTH_TOKEN (should have exactly two periods in it)"
            )
        try:
            auth_token.encode("ascii")
        except UnicodeEncodeError:
            raise Exception(
                "Bad REDROVER_AUTH_TOKEN (should not have any special characters in it)"
            ) from None

        self.gql_client = gql.Client(
            transport=gql.transport.requests.RequestsHTTPTransport(
                url="https://api.redroverk12.com/graphql",
                headers={
                    "Authorization": f"Bearer {auth_token}",
                    "User-Agent": "BlueRover",
                },
            )
        )

        q = get_query("GetMyUserAccess")
        now = datetime.now().strftime("%Y-%m-%d")
        q.variable_values = {
            "positionFromDate": now,
            "positionToDate": now,
        }
        resp = self.gql_client.execute(q)
        self.user_id = resp["userAccess"]["me"]["id"]

        self.debug_mock_response = debug_mock_response

    def get_available_assignments(self) -> list[Assignment]:
        q = get_query("SubJobSearch")
        q.variable_values = {
            "id": self.user_id,
            "limit": 1000,
            "locationIds": [],
            "offset": 0,
            "orgIds": [],
            "positionTypeIds": [],
            "showNonPreferredJobs": False,
            "showPartialAssignmentJobs": True,
            "showRejectedJobs": False,
        }
        if self.debug_mock_response:
            resp = self.debug_mock_response
        else:
            resp = self.gql_client.execute(q)
        asses = []
        for result in resp["vacancy"]["subJobSearch"]["results"]:
            try:
                asses.append(Assignment.from_graphql(result["vacancy"]))
            except Exception:
                self.handle_error(
                    Error.from_exception("Listing had unexpected data", listing=result)
                )
        return asses

    def handle_error(self, err: Error):
        raise NotImplementedError


def main():
    parser = argparse.ArgumentParser("blue-rover")
    parser.add_argument("--debug-mock-response", help=argparse.SUPPRESS, default="")
    args = parser.parse_args()

    debug_mock_response = None
    if args.debug_mock_response:
        with open(args.debug_mock_response) as f:
            debug_mock_response = json.load(f)

    br = BlueRover(
        auth_token=os.environ["REDROVER_AUTH_TOKEN"],
        debug_mock_response=debug_mock_response,
    )
    print(br.get_available_assignments())


if __name__ == "__main__":
    main()
    sys.exit(0)
