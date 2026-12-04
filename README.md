# Budget-App
Final project for cs 452 that uses a scheduler I built to run weekly and update my budget.

## Summary
This is a two-part project. The first part is creating a scheduler on my raspberry pi using a priority queue scheduler. The second part is creating a pipeline that reads my emails (using an email worker), if the email is from USAA and contains a transaction, it will send the transaction to my raspberry pi where it will ingest it and then at the end of the week it will send me a transaction summary to my email.

I used AI to generate this. I will make a different flowchart if my workflow changes, but this is accurate to what I am doing.
<img width="1408" height="768" alt="Gemini_Generated_Image_neaceaneaceaneac" src="https://github.com/user-attachments/assets/ddde7953-2d8a-4b44-90ca-a054fab5a78b" />

Sql table:
|Transactions table col name|type|
|-|-|
|id|bigint|
|date|datetime|
|transaction_name|varcahr(30)|
|trans_amount|float|


# Time Tracking
|Date|Description|Time|
|-|-|-|
|11/18|Setup repo|1hr|
|11/19|Project Design (on paper)|2hr|
|11/21|Work on summary|30 min|
|11/30| Setting up initial scheduler|2 hr|
|12/1| Setting up the budget job|13-1/2 hr|
|12/4| - | - |
|Total|-| - |
