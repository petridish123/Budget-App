# Budget-App
Final project for cs 452 that uses a scheduler I built to run weekly and update my budget.

## Summary
This project utilizes a raspberry pi 3B+ to store data, host a website and run all the scripts necessary. The purpose of this project is to give me an easier way to view my monthly budget and recieve weekly updates on the budget.

So far, the raspi has a cloudflare tunnel set up that displays the budget. I have not completely integrated the email notifications but that is coming. Additionally categories for the budget are not in place just yet.

The rp ingests my tagged emails daily where I get notifications on credit card transactions. The ingested emails are parsed using regex to find the amount and the location. The transaction is then added to the SQLite database if a matching date, location and price transaction is not already in the database.

## Diagrams
I used AI to generate this. I will make a different flowchart if my workflow changes, but this is accurate to what I am doing.
<img width="1408" height="768" alt="Gemini_Generated_Image_neaceaneaceaneac" src="https://github.com/user-attachments/assets/ddde7953-2d8a-4b44-90ca-a054fab5a78b" />


Sql table:
|Transactions table col name|type|
|-|-|
|id|bigint|
|date|datetime|
|transaction_name|varcahr(30)|
|trans_amount|float|


## Demo
link: [budget app](https://snowflakebudget.dev) 
This will not work for anyone other than me since it whitelists emails. (It should at least)

There isn't much to demo since most of it happens on a headless server, but this is the cloudflare dashboard for my budget.
![alt text](final_proj_demo_picture.png)

## Learning outcomes
- Cloudflare tunnels
- Schedulers and how processing jobs work
- Cron (and why this is better than making your own scheduler)
- Setting up a server machine
- Security with a local machine (don't keep your email on a machine that anyone on the internet can access)

## Ai diclosure
I utilized Ai to generate a lot of but not all of the code for this project. I do not currently have any generative ai creating summaries for the emails but I do plan on using jev in the near future to categorize transactions.

## Additional info
-


# Time Tracking
|Date|Description|Time|
|-|-|-|
|11/18|Setup repo|1hr|
|11/19|Project Design (on paper)|2hr|
|11/21|Work on summary|30 min|
|11/30| Setting up initial scheduler|2 hr|
|12/1| Setting up the budget job|13-1/2 hr|
|12/4| Fixing security issues on raspi | 2 Hours |
|12/5| Switching to cloudflare and tailscale| 3 hours|
|12/6| Finished setting up cloudflare on pi| 4 hours|
|12/7| Some more security tweeks and such (on raspi)|3 hours|
|Total|-| 31 |
