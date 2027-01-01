import os
import uuid
from typing import Any, BinaryIO, Optional, Union, cast

import magic
import structlog
from asgiref.sync import sync_to_async
from django.core.exceptions import ObjectDoesNotExist
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.http.response import HttpResponseBase
from pyecharts.charts.chart import Chart
from pyecharts.render import make_snapshot
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.webdriver import WebDriver
from snapshot_selenium import snapshot

from api.models import Resource, ResourceChartDetails, ResourceChartImage
from api.services import activity_log
from api.types.type_resource_chart import chart_base
from api.utils.enums import DataType
from api.utils.storage import attachment_url

logger = structlog.get_logger(__name__)


@sync_to_async
def get_resource_chart(id: uuid.UUID) -> ResourceChartDetails:
    """Get a ResourceChartDetails object by ID."""
    return ResourceChartDetails.objects.get(pk=id)


@sync_to_async
def get_resource_chart_image(id: uuid.UUID) -> ResourceChartImage:
    """Get a ResourceChartImage object by ID."""
    return ResourceChartImage.objects.get(pk=id)


@sync_to_async
def get_resource(id: uuid.UUID) -> Resource:
    """Get resource by id."""
    return Resource.objects.get(id=id)


@sync_to_async
def get_chart_image(id: uuid.UUID) -> ResourceChartImage:
    """Get chart image by id."""
    return ResourceChartImage.objects.get(id=id)


@sync_to_async
def get_resource_response(
    resource: Resource, request: Optional[HttpRequest] = None
) -> HttpResponseBase:
    """Get file response for a resource."""
    # Link-only (platform-imported) resources: we hold no bytes, send the
    # user to the file on the source platform. Still counts as a download.
    if resource.type == DataType.EXTERNAL:
        if not resource.url:
            return JsonResponse({"error": "External resource has no URL"}, status=404)
        resource.download_count += 1
        resource.save(update_fields=["download_count"])
        _track_download(resource, request)
        return HttpResponseRedirect(resource.url)

    file_details = getattr(resource, "resourcefiledetails", None)
    if not file_details or not file_details.file:
        return JsonResponse({"error": "File not found"}, status=404)

    basename = str(file_details.file.name).split("/")[-1] or f"resource_{resource.name}.csv"

    # Dataset files can be large: send the client to a presigned S3 URL instead
    # of streaming the bytes through an app worker.
    response = HttpResponseRedirect(attachment_url(file_details.file, basename))
    # The URL expires in minutes and each hit counts as a download: never cache it.
    response["Cache-Control"] = "no-store"

    resource.download_count += 1
    resource.save(update_fields=["download_count"])

    _track_download(resource, request)
    return response


def _track_download(resource: Resource, request: Optional[HttpRequest]) -> None:
    """Record the download: the organisation's log, and the user's activity stream."""
    user = getattr(request, "user", None)
    activity_log.record_download(resource.dataset, user)
    if user and user.is_authenticated:
        # Import here to avoid circular imports
        from api.activities.resource import track_resource_downloaded

        # Already in a sync thread; tracking must never fail the download
        try:
            with transaction.atomic():
                track_resource_downloaded(user, resource, request)
        except Exception as error:
            logger.error("activity_record_failed", error=str(error))


@sync_to_async
def get_chart_image_response(
    chart_image: ResourceChartImage, request: Optional[HttpRequest] = None
) -> HttpResponseBase:
    """Get file response for a chart image."""
    if not chart_image.image:
        return JsonResponse({"error": "File not found"}, status=404)

    response = FileResponse(chart_image.image.open("rb"), content_type="application/octet-stream")

    # Handle filename and basename explicitly
    default_name = f"chart_{chart_image.id}.png"
    if chart_image.image.name:
        filename = str(chart_image.image.name)
        # Get last part of path, fallback to default if empty
        parts = filename.split("/")
        basename = parts[-1] if parts else default_name
    else:
        basename = default_name

    response["Content-Disposition"] = f'attachment; filename="{basename}"'
    # The dataset page shows chart images with <img>: looking is not downloading
    if not request or request.headers.get("Sec-Fetch-Dest") != "image":
        activity_log.record_download(chart_image, getattr(request, "user", None))
    return response


@sync_to_async
def log_chart_download(chart: ResourceChartDetails, request: HttpRequest) -> None:
    activity_log.record_download(chart, getattr(request, "user", None))


def _as_link(response: HttpResponseBase, request: HttpRequest) -> HttpResponseBase:
    """``?link=1`` gets the redirect's target as JSON. A signed-in page has to
    send its token with a fetch, and a fetch cannot follow the redirect to
    storage, so it asks for the link and then opens it."""
    if not request.GET.get("link") or not isinstance(response, HttpResponseRedirect):
        return response
    link = JsonResponse({"url": response["Location"]})
    link["Cache-Control"] = "no-store"
    return link


async def download(request: HttpRequest, type: str, id: uuid.UUID) -> HttpResponseBase:
    """Handle download requests for resources, chart images, and charts."""
    try:
        if type == "resource":
            try:
                resource = await get_resource(id)
                response = await get_resource_response(resource, request)
                return _as_link(response, request)
            except Resource.DoesNotExist:
                return JsonResponse({"error": "Resource not found"}, status=404)
            except Exception as e:
                return JsonResponse({"error": str(e)}, status=500)

        elif type == "chart_image":
            try:
                chart_image = await get_chart_image(id)
                return await get_chart_image_response(chart_image, request)
            except ResourceChartImage.DoesNotExist:
                return JsonResponse({"error": "Chart image not found"}, status=404)
            except Exception as e:
                return JsonResponse({"error": str(e)}, status=500)

        elif type == "chart":
            try:
                # Fetch the chart asynchronously
                resource_chart = await get_resource_chart(id)

                response = await generate_chart(resource_chart)
                response["Content-Disposition"] = 'attachment; filename="chart.png"'
                await log_chart_download(resource_chart, request)
                return response

            except ObjectDoesNotExist:
                return JsonResponse({"error": "Chart not found"}, status=404)

        return JsonResponse({"error": "Unknown download type"}, status=404)
    except RuntimeError as e:
        if "no running event loop" in str(e):
            import asyncio

            # Create a new event loop if one doesn't exist
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            # Re-run the function with the new loop
            return asyncio.run(download(request, type, id))
        raise


def get_file_resource_response(resource: Resource) -> HttpResponse:
    """Generate an HTTP response for a resource file download."""
    file_obj = cast(UploadedFile, resource.resourcefiledetails.file)
    if file_obj and hasattr(file_obj, "name"):
        # Use magic to get MIME type
        mime_type = magic.from_buffer(file_obj.read(), mime=True)
        file_obj.seek(0)  # Reset file pointer
        response = HttpResponse(file_obj, content_type=mime_type)
        file_name = str(file_obj.name)
        response["Content-Disposition"] = (
            f'attachment; filename="{resource.name}.{os.path.basename(file_name).split(".")[1]}"'
        )
    else:
        response = HttpResponse("File doesn't exist", content_type="text/plain")
    return response


def get_file_chart_image_response(chart_image: ResourceChartImage) -> HttpResponse:
    """Generate an HTTP response for a chart image file download."""
    file_obj = cast(UploadedFile, chart_image.image)
    if file_obj and hasattr(file_obj, "name"):
        # Use magic to get MIME type
        mime_type = magic.from_buffer(file_obj.read(), mime=True)
        file_obj.seek(0)  # Reset file pointer
        response = HttpResponse(file_obj, content_type=mime_type)
        file_name = str(file_obj.name)
        response["Content-Disposition"] = f'attachment; filename="{os.path.basename(file_name)}"'
    else:
        response = HttpResponse("File doesn't exist", content_type="text/plain")
    return response


def get_custom_webdriver() -> WebDriver:
    """Configure and return a custom Selenium WebDriver."""
    chrome_options = Options()
    chrome_options.add_argument("--no-sandbox")  # Bypass OS security model
    chrome_options.add_argument("--disable-dev-shm-usage")  # Overcome limited resource problems
    chrome_options.add_argument("--headless")  # Run headless browser
    chrome_options.add_argument("--disable-gpu")  # Disable GPU for headless browser

    # Specify path to ChromeDriver
    driver: WebDriver = webdriver.Chrome(options=chrome_options)
    return driver


async def generate_chart(resource_chart: ResourceChartDetails) -> HttpResponse:
    """Generate a chart image from a ResourceChartDetails object."""
    chart_ = cast(Chart, await sync_to_async(chart_base)(resource_chart))
    chart_.render("snapshot.html")

    # Get custom webdriver
    driver = get_custom_webdriver()

    # Make snapshot
    make_snapshot(snapshot, chart_.render(), "chart.png", driver=driver)

    # Clean up
    driver.quit()
    try:
        os.remove("snapshot.html")
    except FileNotFoundError:
        pass

    # Return the image file
    try:
        with open("chart.png", "rb") as f:
            response = HttpResponse(f.read(), content_type="image/png")
        os.remove("chart.png")
    except FileNotFoundError:
        response = HttpResponse("Chart image not found", content_type="text/plain")
    return response
