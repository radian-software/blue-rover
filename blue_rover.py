#!/usr/bin/env python3

import dotenv

dotenv.load_dotenv()

import argparse
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import traceback
from typing import Any, Callable, Tuple

import gql
import gql.transport.requests

this_dir = Path(__file__).parent.resolve()
data_dir = this_dir / "data"


@functools.cache
def get_query(name: str) -> gql.GraphQLRequest:
    with open(this_dir / "queries" / f"{name}.graphql") as f:
        return gql.gql(f.read())


class Decision(Enum):
    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    NOTIFY = "NOTIFY"
    ERROR = "ERROR"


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

    def __str__(self):
        return f"{self.first} {self.last}"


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

    def __str__(self):
        fmt = "%Y-%m-%d"
        if self.start == self.end:
            return self.start.strftime(fmt)
        return f"{self.start.strftime(fmt)} to {self.end.strftime(fmt)}"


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

    def __str__(self):
        fmt = "%H:%M"
        return f"{self.start.strftime(fmt)} to {self.end.strftime(fmt)}"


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

    def __str__(self):
        return f"{self.street}, {self.city} {self.postal_code}"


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

    def __str__(self):
        return f"{self.name} in {self.street_address.city}"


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

    def __str__(self):
        return f"{self.job_name} at {self.school} on {self.date_range} from {self.time_range}"


@dataclass
class Error:
    event: str
    traceback: str
    params: dict

    @staticmethod
    def from_exception(event: str, **params) -> Error:
        return Error(
            event=event,
            traceback=traceback.format_exc().strip(),
            params=params,
        )


class BlueRover:

    def __init__(
        self,
        decider: Callable[[Assignment], Decision],
        *,
        should_setup_client: bool = False,
        auth_token: str,
    ):
        self.decider = decider
        self.has_client = should_setup_client
        if should_setup_client:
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

    def log(self, text: str, *, as_test: bool):
        print()
        if not as_test:
            ts = datetime.now().strftime("At time [%Y-%m-%d %H:%M:%S],")
            text = f"{ts}\n{text}"
        print(text)
        if not as_test:
            with open(data_dir / "actions.log", "a") as f:
                f.write("\n" + text + "\n")

    def decide_assignment(
        self, raw_ass: RawAssignment
    ) -> Tuple[Assignment | None, Decision, str]:
        ass = None
        try:
            ass = Assignment.from_graphql(raw_ass.data["vacancy"])
            return ass, self.decider(ass), ""
        except Exception:
            return ass, Decision.ERROR, traceback.format_exc()

    def process_assignment(self, raw_ass: RawAssignment, *, as_test: bool):
        ass, decision, trace = self.decide_assignment(raw_ass)
        report = f"Evaluated assignment with hexadecimal identifier {raw_ass.digest}"
        if ass:
            report += f"\n({ass})"
        report += f"\nwith result [{decision}]"
        if trace:
            report += f"\ndue to the following error:\n\n{trace}"
        self.log(report, as_test=as_test)

    def get_available_assignments(self) -> list[RawAssignment]:
        if not self.has_client:
            raise RuntimeError("Cannot get_available_assignments without client setup")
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
        resp = self.gql_client.execute(q)
        asses = []
        for result in resp["vacancy"]["subJobSearch"]["results"]:
            asses.append(RawAssignment.from_graphql(result))
        return asses

    def process_available_assignments(self):
        asses = self.get_available_assignments()
        for ass in asses:
            self.process_assignment(ass, as_test=False)


class RawAssignment:

    data: dict
    digest: str

    @staticmethod
    def from_graphql(data) -> RawAssignment:
        ass = RawAssignment()
        ass.data = data
        ass.digest = hashlib.md5(json.dumps(data, sort_keys=True).encode()).hexdigest()
        path = data_dir / "assignments-by-id" / (ass.digest + ".json")
        tmp_path = path.parent / f"{ass.digest}.tmp"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.unlink(missing_ok=True)
        with open(tmp_path, "w") as f:
            json.dump(data, f, sort_keys=True, indent=2)
            f.write("\n")
        tmp_path.rename(path)
        return ass

    @staticmethod
    def from_digest(digest) -> RawAssignment:
        ass = RawAssignment()
        ass.digest = digest
        with open(data_dir / "assignments-by-id" / (digest + ".json")) as f:
            ass.data = json.load(f)
        return ass


def main():
    parser = argparse.ArgumentParser("blue-rover")
    parser.add_argument(
        "-t",
        "--test",
        help="Hexadecimal identifier of past listing to re-test",
        default="",
    )
    args = parser.parse_args()

    test_assignment = None
    if args.test:
        test_assignment = RawAssignment.from_digest(args.test)

    import blue_rover_decider

    br = BlueRover(
        decider=blue_rover_decider.decide,
        should_setup_client=not test_assignment,
        auth_token=os.environ.get("REDROVER_AUTH_TOKEN", "<missing>"),
    )
    if test_assignment:
        br.process_assignment(test_assignment, as_test=True)
    else:
        print(
            "Will check for available jobs now and every 5 seconds until interrupted."
        )
        while True:
            br.process_available_assignments()
            time.sleep(5)


if __name__ == "__main__":
    main()
    sys.exit(0)
